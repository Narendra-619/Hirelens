# HireLens

**AI-assisted, human-in-the-loop hiring pipeline with deterministic ATS scoring, isolated multi-language coding sandboxes, and proctored spoken HR interviews.**

[![Live Demo](https://img.shields.io/badge/Live_Demo-Vercel-000000?logo=vercel)](https://resume-screener-resume-screener-rea.vercel.app/)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![React](https://img.shields.io/badge/Frontend-React_18_%2B_Vite-61DAFB?logo=react&logoColor=black)](https://react.dev/)
[![Tailwind CSS](https://img.shields.io/badge/Styling-Tailwind_CSS_3-38B2AC?logo=tailwindcss&logoColor=white)](https://tailwindcss.com/)
[![Supabase](https://img.shields.io/badge/Data-Supabase-3ECF8E?logo=supabase&logoColor=white)](https://supabase.com/)
[![Terraform](https://img.shields.io/badge/IaC-Terraform-7B42BC?logo=terraform&logoColor=white)](https://www.terraform.io/)
[![AWS](https://img.shields.io/badge/Cloud-AWS-232F3E?logo=amazonaws&logoColor=white)](https://aws.amazon.com/)

---

## Live Demo & Screenshots

- **Live Demo:** [https://resume-screener-resume-screener-rea.vercel.app/](https://resume-screener-resume-screener-rea.vercel.app/)
- **Screenshots:** LinkedIn post link coming soon *(covers Candidate Dashboard, Recruiter Dashboard, VPC Resource Map, CloudFront Origins, CloudWatch Dashboard, Grafana Cloud Dashboard, and GitHub Actions CI/CD)*.

---

## Features

| Role | What they can do |
| :--- | :--- |
| **Candidates** | Email/OTP signup & login, apply with PDF/DOCX/TXT resume, view Round 1 ATS report card & gaps, take Round 2 timed MCQs + coding test, complete Round 3 spoken HR interview with mic check, withdraw or delete own application (subject to 90-day per-role cooldown), report issues. |
| **Recruiters** | Filter candidate pool by role, status, stage, ATS band, proctoring severity, search, and time period (`All time`, `7d`, `30d`, `90d`, custom range); inspect evidence, scorecards, transcripts, and snapshots; promote/hold/reject/offer; record notes and handle complaints. |
| **Admins** | Create and enable/disable recruiter accounts, view platform stats, permanently purge any single application, or bulk-purge applications by custom date range with dry-run preview (preserving anti-duplicate cooldowns only for applications `< 90` days old and pruning expired cooldowns globally). |

---

## The Three Rounds

| Round | Flow & Scoring | What AI Does | What Humans / Rules Decide |
| :--- | :--- | :--- | :--- |
| **1. ATS Screening** | PDF/DOCX/TXT parsed, scored deterministically against role requirements (`round1-rules-v4`). Full weights in [docs/scoring.md](docs/scoring.md). | **Gemini** extracts structured evidence only (skills, experience, projects, gaps). Explicitly prompted **not** to assign a score or decision (`ai_score` stored as `NULL`). | **Never auto-rejects.** All applications start as `Submitted`; recruiters shortlist, hold, or reject. |
| **2. Technical Assessment** | 18 MCQs + 2 coding problems executed in isolated sandboxes (Python, JS, C, C++, Java). Tier-normalized 70% MCQ / 30% coding. Anti-stub rule suppresses credit if only zero/empty test cases pass. | **Gemini** dynamically generates questions with a second-pass quality/difficulty review gate (falling back to the pre-audited static bank if needed). | **`>= 80%`** (clean) auto-advances to Round 3 · **`50%–<80%`** (or all coding passed / flagged) goes to recruiter review · **`< 50%`** (without all coding passed) is **auto-disqualified** (`Rejected` / `Closed`). |
| **3. Spoken HR Interview** | Browser records spoken answers + runs client-side MediaPipe proctoring. Embedded background worker (`backend/worker.py` optional standalone) transcribes and scores. | **Deepgram (`nova-3`)** transcribes audio (no LLM STT fallback). **Gemini** evaluates dimensions; weighted overall score is computed in Python. | Completed interviews stay **`Under Review`** until a recruiter makes the final decision. Scores within ±3 of thresholds (55 / 65) or flagged for spoken prompt injection become `Hold`. Proctoring flags are advisory only. |

Detailed weights and thresholds:
- [docs/scoring.md](docs/scoring.md)
- [docs/proctoring.md](docs/proctoring.md)

---

## Architecture

### (a) Live Demo Deployment — Vercel + Render + Vercel Sandbox + Supabase

> **Observability:** The backend exposes Prometheus metrics at `GET /metrics` (guarded by `METRICS_TOKEN` bearer auth) via `prometheus-fastapi-instrumentator`, scraped by Grafana Cloud.

```mermaid
flowchart LR
  User["Browser (Candidate / Recruiter / Admin)"]
  Vercel["Vercel (React 18 + Vite SPA)"]
  Render["Render Web Service (FastAPI Docker)"]
  VSB["Vercel Sandbox (Firecracker microVM, deny_all net)"]
  Supa["Supabase (Postgres + Auth + Storage)"]
  AI["Gemini API + Deepgram STT"]
  Brevo["Brevo HTTP API / SMTP"]
  Grafana["Grafana Cloud (Prometheus /metrics)"]

  User -->|HTTPS| Vercel
  User -->|HTTPS REST| Render
  User -->|Supabase Auth| Supa
  Render -->|CODE_EXECUTION_MODE=vercel| VSB
  Render -->|service_role| Supa
  Render --> AI
  Render --> Brevo
  Render -->|GET /metrics bearer-auth| Grafana
```

### (b) AWS Infrastructure — Terraform (`AWS-INFRA/`)

> **Cost note:** The AWS stack was **deployed, verified end-to-end (including Docker-out-of-Docker sandbox execution across all 5 languages), screenshotted, and then torn down (`terraform destroy`)** to avoid ongoing NAT Gateway and ALB hourly charges.

```mermaid
flowchart TB
  User["Browser"]
  CF["CloudFront Distribution (HTTPS)"]
  S3["Private S3 Bucket (React dist via OAC)"]
  ALB["Application Load Balancer (Public Subnets)"]
  NAT["NAT Gateway + EIP (Public Subnet)"]
  EC2["Private EC2 / ASG (Docker: FastAPI + Sandbox)"]
  ECR["Amazon ECR (backend + runner images)"]
  SSM["SSM Parameter Store (/hirelens/prod/env SecureString)"]
  CW["CloudWatch (Logs, Dashboard, 3 Alarms) + SNS"]
  Ext["Supabase / Gemini / Deepgram / Brevo"]

  User --> CF
  CF -->|default /*| S3
  CF -->|/api/* + strip-api-prefix fn| ALB
  ALB -->|HTTP :8000| EC2
  EC2 --> NAT
  NAT --> ECR
  NAT --> SSM
  NAT --> Ext
  EC2 -.->|metrics / logs| CW
  ALB -.->|metrics| CW
```

Terraform modules in `AWS-INFRA/modules/`:
- `VPC` — VPC, IGW, 2 public subnets, 2 private subnets, 1 NAT Gateway + EIP, route tables
- `Security` — `alb_sg` (80/443 in) and `app_sg` (8000 only from `alb_sg`, no SSH port 22)
- `ALB` — internet-facing ALB, target group on `:8000` (`/health/live`), HTTP listener
- `Compute` — IAM role (`AmazonEC2ContainerRegistryReadOnly`, `AmazonSSMManagedInstanceCore`, scoped `ssm:GetParameter`), Launch Template pulling `/hirelens/prod/env` + both ECR images, ASG in private subnets
- `S3` — private frontend bucket (`force_destroy = true`, public access blocked)
- `CloudFront` — OAC to S3, ALB origin, `strip-api-prefix` CloudFront Function on `/api/*`, SPA 403/404 fallback
- `CloudWatch` — log group (7-day retention), SNS email alerts, 3 alarms (ALB 5xx, unhealthy hosts, ASG CPU), overview dashboard

---

## Security

- **Isolated code execution (fail-closed):** No host execution fallback.
  - Docker mode (`CODE_EXECUTION_MODE=sandbox`): `--network none`, `--read-only`, `--tmpfs /tmp:rw,nosuid,nodev,exec,size=64m`, `--user 65534:65534`, `--cap-drop ALL`, `--security-opt no-new-privileges`, memory/CPU/PID/file-size/nofile limits.
  - Vercel mode (`CODE_EXECUTION_MODE=vercel`): isolated Firecracker microVM with `NetworkPolicy.deny_all()`.
- **Database & storage lockdown:** Migration `011_rls_client_lockdown.sql` revokes direct client table privileges and applies restrictive RLS policies; `010_round3_storage_policies.sql` locks media buckets to `service_role`.
- **Access control:** Role guards (`require_admin`, recruiter, candidate ownership checks) enforced in FastAPI dependencies using Supabase JWT verification.
- **Abuse & rate limits:** In-memory sliding-window rate limits returning `429` on application submissions and code execution (`backend/routers/applications.py`). Security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`) and upload size enforcement (`413`) via middleware in `backend/main.py`.
- **Cooldown & anti-gaming:** 90-day per-role re-apply cooldown (`application_cooldowns`), anti-stub coding credit suppression, atomic Round 2/3/OTP RPCs, and prompt-injection checks on Round 3 transcripts.
- **Privacy & retention:** No continuous video recording; event-triggered snapshots only. Automated weekly cleanup via [`.github/workflows/media-retention-purge.yml`](.github/workflows/media-retention-purge.yml) (`purge_expired_media.py --days 90 --apply`).
- **No SSH exposed on AWS:** Private EC2 instances have no public IP and are managed via IAM + SSM Session Manager.

---

## Local Setup

### Backend

```bash
pip install -r backend/requirements.txt
cp .env.example .env   # fill in your values; never commit .env
python -m uvicorn backend.main:app --reload --host 0.0.0.0 --port 8000
```

Health checks:
- `GET /health/live` — liveness (`{"status":"ok"}`)
- `GET /health/ready` — returns `200` only if database, auth, storage bucket, and `schema_readiness_probe()` RPC all pass (otherwise `503`).

### Frontend

```bash
cd resume-screener-react
npm install
npm run dev            # runs on http://localhost:3000 with /api proxy
```

### Optional: Local Docker Sandbox

```bash
docker build -f sandbox/Dockerfile -t hirelens-runner:latest .
# Set in .env:
# CODE_EXECUTION_MODE=sandbox
# SANDBOX_IMAGE=hirelens-runner:latest
```

---

## Environment Variables (Names Only)

### Backend (`.env`)

| Group | Variables |
| :--- | :--- |
| **Supabase** | `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_DB_URL` *(optional, for `apply_schema.py`)* |
| **App & CORS** | `APP_ENV`, `FRONTEND_URL`, `ALLOWED_ORIGINS`, `MAX_UPLOAD_MB`, `REAPPLY_COOLDOWN_DAYS`, `OTP_STORE_BACKEND` |
| **Storage** | `STORAGE_PROVIDER`, `RESUME_BUCKET`, `HR_SNAPSHOTS_BUCKET`, `HR_AUDIO_BUCKET`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION`, `AWS_S3_BUCKET` *(optional S3)* |
| **AI & STT** | `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_MODELS`, `GEMINI_REVIEW_MODELS`, `DEEPGRAM_API_KEY`, `STT_MODEL`, `STT_LANGUAGE`, `STT_TIMEOUT_SECONDS`, `STT_MAX_ATTEMPTS`, `STT_MIN_CONFIDENCE`, `STT_LOW_WORD_CONFIDENCE`, `STT_MAX_UNCLEAR_RATIO` |
| **Code Execution** | `CODE_EXECUTION_MODE` (`disabled` \| `sandbox` \| `vercel`), `CODE_EXECUTION_TIMEOUT_SECONDS`, `SANDBOX_DOCKER_COMMAND`, `SANDBOX_IMAGE`, `SANDBOX_CONTAINER_TIMEOUT_SECONDS`, `SANDBOX_MEMORY_MB`, `SANDBOX_CPUS`, `SANDBOX_PIDS_LIMIT`, `SANDBOX_OUTPUT_KB`, `SANDBOX_MAX_CONCURRENCY` |
| **Vercel Sandbox** | `VERCEL_TOKEN`, `VERCEL_TEAM_ID`, `VERCEL_PROJECT_ID`, `VERCEL_SANDBOX_SNAPSHOT_ID`, `VERCEL_SANDBOX_IMAGE` |
| **Email** | `EMAIL`, `EMAIL_API` *(Brevo HTTP API, tried first)*, `RECRUITER_NOTIFICATION_EMAIL`, `SMTP_FROM_EMAIL`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` *(fallback)* |
| **Worker** | `ROUND3_EMBEDDED_WORKER` *(default `true`; run `python -m backend.worker` separately if `false`)* |

### Frontend (`resume-screener-react/.env.local`)

`VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY`, `VITE_API_URL`

---

## Database Migrations (`backend/sql/`)

Apply in order in the Supabase SQL Editor (or run `python -m backend.apply_schema` with `SUPABASE_DB_URL` set):

| File | Purpose |
| :--- | :--- |
| `001_schema.sql` | Base schema (required) |
| `002_scoring.sql` | Optional scoring enrichment |
| `003_optimizations.sql` | Optional indexes and list-view helpers |
| `004_round3_proctoring.sql` | Round 3 attempts, answers, proctoring tables, and buckets |
| `005_security_and_constraints.sql` | RLS policies, round-status constraint, duplicate-app unique index |
| `006_round3_question_bank.sql` | Seeded Round 3 question bank |
| `007_signup_otps.sql` | Durable signup OTP storage shared across workers |
| `008_round3_attempt_uniqueness.sql` | One active Round 3 attempt per application |
| `009_round3_phase2_hardening.sql` | **Historical — excluded automatically by `apply_schema.py`** (schema recreated by `012`; one-off repair lives in `backend/repairs/`) |
| `010_round3_storage_policies.sql` | `service_role`-only storage policies for media buckets |
| `011_rls_client_lockdown.sql` | Revokes client table privileges and restricts direct `anon`/`authenticated` access |
| `012_round3_atomic_state.sql` | `hr_answers` uniqueness, `round3_merge_answer`, atomic `round3_apply_state` RPC |
| `013_atomic_round2_and_delete.sql` | Atomic `round2_submit_atomic` and `delete_application_atomic` RPCs |
| `014_schema_readiness.sql` | `schema_readiness_probe()` RPC used by `/health/ready` |
| `015_atomic_otp_attempts.sql` | Atomic OTP attempt tracking |
| `016_atomic_round2_guards.sql` | Atomic Round 2 state guards |
| `017_round3_pending_queue_rpc.sql` | Round 3 pending evaluation queue RPC |
| `018_fix_round3_pending_queue_rpc.sql` | Fix for Round 3 pending evaluation queue RPC |
| `019_application_role_cooldown.sql` | `application_cooldowns` table for 90-day per-role re-apply cooldown |

> **Note:** `014_schema_readiness.sql` currently probes `001` and `004`–`013` (plus `002`/`003` as optional). It does **not** yet verify migrations `015`–`019`.

---

## Tests & Checks

```bash
python -m compileall -q backend
python -m pytest -q backend/tests
cd resume-screener-react
npm run lint
npm run build
```

*(Running `test_sandbox_isolation.py` requires a live local Docker daemon.)*

---

## Deployment

### Target A: Vercel + Render + Vercel Sandbox

1. **Render (Backend):** Create a Blueprint from [`render.yaml`](render.yaml). Set Supabase, Gemini, Deepgram, Brevo, and Vercel Sandbox env vars (`CODE_EXECUTION_MODE=vercel`, `VERCEL_TOKEN`, `VERCEL_TEAM_ID`, `VERCEL_PROJECT_ID`).
   - To enable **C, C++, and Java** alongside Python & JS on Vercel Sandbox, run `python3 sandbox/create_vercel_snapshot.py` once (on Linux/WSL) and set `VERCEL_SANDBOX_SNAPSHOT_ID` on Render.
2. **Vercel (Frontend):** Import `resume-screener-react` (Vite). [`resume-screener-react/vercel.json`](resume-screener-react/vercel.json) handles SPA rewrites. Set `VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY`, and `VITE_API_URL` (your Render HTTPS URL, no `/api` suffix).
3. **CORS & Auth:** Set `FRONTEND_URL` and `ALLOWED_ORIGINS` on Render to your exact Vercel origin (no path, no trailing slash). Add the same URL to Supabase Auth URL Configuration.

### Target B: AWS (Terraform)

1. Push backend & sandbox images to your ECR repositories (`resume-screener-backend:latest` and `hirelens-runner:demo`).
2. Store your production `.env` in **AWS SSM Parameter Store** as `SecureString` at `/hirelens/prod/env`.
3. Create `AWS-INFRA/terraform.tfvars` (gitignored) with `aws_region`, `backend_image_uri`, `sandbox_image_uri`, `frontend_bucket_name`, and `alert_email`.
4. Provision:
   ```bash
   cd AWS-INFRA
   terraform init
   terraform apply
   ```
5. Build & upload the frontend:
   ```bash
   cd ../resume-screener-react
   echo "VITE_API_URL=https://<your-cloudfront-domain>/api" > .env.production.local
   npm run build
   aws s3 sync dist/ s3://<frontend_bucket_name>/ --delete
   ```
6. **Tear down to avoid ongoing NAT Gateway / ALB charges:**
   ```bash
   cd ../AWS-INFRA
   terraform destroy
   ```
   Confirm in the AWS Console that no NAT Gateway, ALB, or unattached Elastic IP remains.

### CI/CD & Scheduled Jobs (`.github/workflows/`)

- [`backend-ci-cd.yml`](.github/workflows/backend-ci-cd.yml) — runs import & unit tests on `backend/**` changes, builds & pushes `backend/Dockerfile` (`:latest` + `:<sha>`) to ECR, and triggers an ASG instance refresh if the ASG is deployed.
- [`media-retention-purge.yml`](.github/workflows/media-retention-purge.yml) — runs `purge_expired_media.py --days 90 --apply` every Sunday at `03:00 UTC` (plus manual trigger).

---

## Key Design Decisions & Challenges

- **Why EC2 + ASG instead of EKS:** For a single API + Docker-out-of-Docker runner workload, EKS adds control-plane cost and cluster operational overhead with little benefit. Private EC2 + ASG + ALB + CloudWatch gives full VM access for `/var/run/docker.sock` and zero-SSH SSM management at a fraction of the cost.
- **Zero-touch EC2 replacement:** Moving `/opt/app/.env` into SSM Parameter Store (`/hirelens/prod/env`) lets ASG instance refreshes and CI/CD rollouts replace instances cleanly without manual SSH/SSM editing.
- **Same-origin CloudFront API routing:** A 6-line CloudFront Function strips `/api` before forwarding to the ALB, eliminating mixed-content errors and keeping React routes (`/recruiter`, `/admin`, `/applications/:id`) from colliding with FastAPI routes.
- **Dual sandbox backends:** Keeping Docker (`sandbox`) for AWS VMs and adding Firecracker microVMs (`vercel`) for Render lets the always-on demo run all 5 languages without requiring privileged Docker-in-Docker on PaaS hosts.

---

## Known Limitations & Roadmap

- **Render free-tier cold starts:** First request after idle spin-down takes ~30–60s.
- **In-memory rate limiting:** Per-process sliding windows reset on restart and are not shared across multiple workers/instances.
- **Readiness probe gap:** `schema_readiness_probe()` in `014_schema_readiness.sql` does not yet verify migrations `015`–`019`.
- **Recruiter time-period filter:** Currently filters the loaded page client-side; move `from`/`to` date filtering server-side for large datasets.
- **Observability:** CloudWatch is built for AWS; Prometheus `GET /metrics` (bearer-protected via `METRICS_TOKEN`) + Grafana Cloud dashboard monitors the Vercel/Render deployment.
- **Client-side proctoring:** Browser-based detection cannot be strictly tamper-proof against modified clients; server-side scoring only guarantees client scores/severities aren't trusted.

### Planned for v2
- **Simulation Mode:** A candidate-facing practice flow (separate from live applications and 90-day cooldowns) where candidates select a **company tier** (e.g., **Startup**, **Service-Based**, or **Product-Based**) and go through all 3 rounds — with resume cutoffs, technical difficulty, skill tests, and optional GitHub repository signals scaled to that tier.

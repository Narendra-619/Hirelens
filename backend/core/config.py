from functools import lru_cache
from pathlib import Path

# pyrefly: ignore[missing-import]
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    supabase_url: str
    supabase_anon_key: str = ""
    supabase_service_role_key: str
    gemini_api_key: str = ""
    gemini_model: str = "gemini-flash-lite-latest"
    # Ordered fallback chain used when the primary model is overloaded (503) or
    # rate limited (429). Prioritize the fast, high-availability lite models first.
    gemini_models: str = (
        "gemini-flash-lite-latest,gemini-3.5-flash-lite,gemini-3.5-flash"
    )
    # Optional independent model chain for the Round 2 content review gate.
    # Empty means "use the generation chain".  Set this to a different model
    # when available so the reviewer cannot rubber-stamp its own output.
    gemini_review_models: str = ""

    # Round 3 speech-to-text. Deepgram is the dedicated transcriber; a
    # general-purpose LLM must never be used as an STT fallback because it can
    # invent fluent speech when the recording is silent or mostly noise.
    deepgram_api_key: str = ""
    stt_model: str = "nova-3"
    stt_language: str = "en"
    stt_detect_language: bool = False
    stt_filler_words: bool = False
    stt_timeout_seconds: float = 60.0
    stt_max_attempts: int = 3
    stt_min_confidence: float = 0.80
    stt_low_word_confidence: float = 0.55
    stt_max_unclear_ratio: float = 0.20

    # Round 3 answer latency budget. One deadline covers the whole answer
    # pipeline, and each stage may only use the time that remains. Without
    # this, STT and the model chain can each exhaust their own retry budget and
    # hold a candidate request open for several minutes.
    round3_answer_budget_seconds: float = 75.0
    round3_stt_timeout_seconds: float = 12.0
    round3_stt_max_attempts: int = 2
    round3_llm_timeout_seconds: float = 30.0
    round3_llm_max_models: int = 2
    round3_llm_max_retries: int = 1
    # After this many consecutive exhausted evaluations, stop paying the full
    # model budget on every answer. One short probe is allowed per cooldown
    # window; the rest are saved immediately for recruiter review.
    round3_evaluator_breaker_failures: int = 2
    round3_evaluator_breaker_cooldown_seconds: float = 60.0
    round3_evaluator_probe_timeout_seconds: float = 15.0

    # Round 3 answer ingestion is decoupled from AI evaluation: the upload
    # request stores the clip and returns immediately while a background worker
    # transcribes and scores it. These settings control that worker and the
    # bounded microphone check on the practice question.
    round3_embedded_worker: bool = True
    round3_worker_poll_seconds: float = 15.0
    round3_worker_batch_size: int = 10
    round3_worker_concurrency: int = 2
    round3_eval_lease_seconds: float = 180.0
    round3_eval_max_attempts: int = 3
    round3_practice_check_timeout_seconds: float = 8.0

    # Round 2 Technical Quiz generation deadlines and outage circuit breaker.
    round2_llm_timeout_seconds: float = 90.0
    round2_mcq_generation_timeout_seconds: float = 180.0
    round2_max_retry_passes: int = 3
    round2_max_mcq_rewrites: int = 5
    round2_generation_budget_seconds: float = 420.0
    round2_breaker_failures: int = 3
    round2_breaker_cooldown_seconds: float = 300.0

    app_env: str = "development"
    # Public base URL of the candidate/recruiter web app. Notification emails
    # link here, so a production deployment must set FRONTEND_URL or every
    # "Open candidate portal" button points at localhost.
    frontend_url: str = "http://localhost:5173"
    allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000,http://localhost:5173,http://127.0.0.1:5173"
    # How long a candidate must wait before re-applying to the same job role
    # after withdrawing, deleting, or being rejected (prevents delete/reapply gaming).
    reapply_cooldown_days: int = 90
    max_upload_mb: int = 10
    resume_bucket: str = "resumes"
    hr_snapshots_bucket: str = "hr-snapshots"
    hr_audio_bucket: str = "hr-audio"
    storage_provider: str = "supabase"
    supabase_db_url: str = ""
    # A hung PostgREST or storage call must not hold a candidate request open
    # indefinitely. These are deliberately explicit: the Supabase defaults are
    # much longer than the browser's answer-upload deadline.
    supabase_postgrest_timeout_seconds: float = 15.0
    supabase_storage_timeout_seconds: int = 15
    # Signup OTP persistence: "supabase" uses public.signup_otps (sql/007) and
    # falls back to per-process memory when the table is unreachable; "memory"
    # keeps codes in the process only (single-worker development).
    otp_store_backend: str = "supabase"

    # Outbound email. Brevo's HTTP API (EMAIL_API) is tried first; SMTP is the
    # fallback. EMAIL is the verified sender address shown to candidates.
    email: str = ""
    email_api: str = ""
    # Comma-separated inbox(es) notified when a candidate completes Round 1/2/3.
    # Leave empty to disable recruiter progress alerts.
    recruiter_notification_email: str = ""
    smtp_from_email: str = "noreply@hirelens.com"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""

    # Candidate code execution is disabled unless an isolated runner is
    # configured. The API process must never execute candidate or reference
    # code directly on the host.
    #
    # Allowed values:
    #   disabled - never execute code (default everywhere)
    #   sandbox  - execute only inside the configured Docker sandbox image
    #   vercel   - execute inside isolated Vercel Sandbox Firecracker microVMs
    code_execution_mode: str = "disabled"
    code_execution_timeout_seconds: float = 10.0
    sandbox_docker_command: str = "docker"
    sandbox_image: str = "hirelens-runner:latest"
    sandbox_container_timeout_seconds: float = 30.0
    sandbox_memory_mb: int = 768
    sandbox_cpus: float = 1.0
    sandbox_pids_limit: int = 128
    sandbox_output_kb: int = 64
    sandbox_max_concurrency: int = 4

    # Optional bearer token guarding GET /metrics for Prometheus / Grafana Cloud.
    metrics_token: str = ""

    # Vercel Sandbox credentials (used when CODE_EXECUTION_MODE=vercel).
    vercel_token: str = ""
    vercel_team_id: str = ""
    vercel_project_id: str = ""
    vercel_sandbox_snapshot_id: str = ""
    vercel_sandbox_image: str = ""

    @property
    def gemini_model_list(self) -> list[str]:
        """Returns the deduplicated model chain, primary model first."""
        ordered: list[str] = []
        for model in [self.gemini_model, *(self.gemini_models or "").split(",")]:
            name = (model or "").strip()
            if name and name not in ordered:
                ordered.append(name)
        return ordered

    @property
    def gemini_review_model_list(self) -> list[str]:
        """Returns the reviewer chain, falling back to the generator chain."""
        explicit: list[str] = []
        for model in (self.gemini_review_models or "").split(","):
            name = (model or "").strip()
            if name and name not in explicit:
                explicit.append(name)
        return explicit or self.gemini_model_list

    @property
    def allowed_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]

    @property
    def recruiter_notification_emails(self) -> list[str]:
        return [
            addr.strip()
            for addr in (self.recruiter_notification_email or "").split(",")
            if addr.strip()
        ]

    @property
    def is_development(self) -> bool:
        return self.app_env.lower() in {"development", "dev", "local"}

    @property
    def code_execution_enabled(self) -> bool:
        """True only when an isolated sandbox runner is explicitly configured.

        Legacy values such as ``auto`` and ``local_unsafe`` deliberately do not
        enable execution: there is no host fallback.
        """
        mode = (self.code_execution_mode or "disabled").strip().lower()
        return mode in {"sandbox", "vercel"}


@lru_cache
def get_settings() -> Settings:
    return Settings()

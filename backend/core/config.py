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
    stt_timeout_seconds: float = 60.0
    stt_max_attempts: int = 3
    stt_min_confidence: float = 0.80
    stt_low_word_confidence: float = 0.55
    stt_max_unclear_ratio: float = 0.20

    app_env: str = "development"
    # Public base URL of the candidate/recruiter web app. Notification emails
    # link here, so a production deployment must set FRONTEND_URL or every
    # "Open candidate portal" button points at localhost.
    frontend_url: str = "http://localhost:5173"
    allowed_origins: str = "http://localhost:3000,http://localhost:5173"
    max_upload_mb: int = 10
    resume_bucket: str = "resumes"
    hr_snapshots_bucket: str = "hr-snapshots"
    hr_audio_bucket: str = "hr-audio"
    storage_provider: str = "supabase"
    supabase_db_url: str = ""
    # Signup OTP persistence: "supabase" uses public.signup_otps (sql/007) and
    # falls back to per-process memory when the table is unreachable; "memory"
    # keeps codes in the process only (single-worker development).
    otp_store_backend: str = "supabase"

    # Outbound email. Brevo's HTTP API (EMAIL_API) is tried first; SMTP is the
    # fallback. EMAIL is the verified sender address shown to candidates.
    email: str = ""
    email_api: str = ""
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
    code_execution_mode: str = "disabled"
    code_execution_timeout_seconds: float = 10.0
    sandbox_docker_command: str = "docker"
    sandbox_image: str = "hirelens-runner:latest"
    sandbox_container_timeout_seconds: float = 30.0
    sandbox_memory_mb: int = 768
    sandbox_cpus: float = 1.0
    sandbox_pids_limit: int = 128
    sandbox_output_kb: int = 64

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
    def is_development(self) -> bool:
        return self.app_env.lower() in {"development", "dev", "local"}

    @property
    def code_execution_enabled(self) -> bool:
        """True only when an isolated sandbox runner is explicitly configured.

        Legacy values such as ``auto`` and ``local_unsafe`` deliberately do not
        enable execution: there is no host fallback.
        """
        mode = (self.code_execution_mode or "disabled").strip().lower()
        return mode == "sandbox"


@lru_cache
def get_settings() -> Settings:
    return Settings()

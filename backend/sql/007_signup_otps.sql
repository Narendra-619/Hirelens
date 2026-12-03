-- 007_signup_otps.sql
-- Migration 007: Durable storage for signup verification codes.
--
-- Without this table the API keeps codes in process memory, so a code sent by
-- one uvicorn worker cannot be verified by another and every restart or
-- deploy drops codes candidates are still typing. Codes are stored hashed
-- (HMAC-SHA256 keyed with the service-role secret) and the resend cooldown and
-- failed-attempt counter live here too, so they hold across workers.
--
-- The backend prunes rows whose expires_at has passed, and falls back to
-- memory automatically when this table is missing.

create table if not exists public.signup_otps (
    email      text primary key,
    code_hash  text not null,
    full_name  text not null default '',
    attempts   integer not null default 0,
    created_at timestamptz not null default now(),
    expires_at timestamptz not null
);

create index if not exists idx_signup_otps_expires_at
    on public.signup_otps (expires_at);

-- No policies on purpose: only the backend's service role may read or write
-- verification codes, so anon/authenticated keys cannot enumerate them.
alter table public.signup_otps enable row level security;
revoke all on public.signup_otps from anon, authenticated;

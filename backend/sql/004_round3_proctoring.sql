-- 004_round3_proctoring.sql: Schema for Round 3 AI-evaluated HR Interview and In-Browser Proctoring
-- Run this migration in Supabase Dashboard -> SQL Editor.

create extension if not exists pgcrypto;

-- ---------------------------------------------------------------------------
-- 1. hr_attempts: Candidate attempt session for Round 3
-- ---------------------------------------------------------------------------
create table if not exists public.hr_attempts (
    id uuid primary key default gen_random_uuid(),
    application_id uuid not null references public.applications(id) on delete cascade,
    status text not null default 'in_progress'
        check (status in ('in_progress', 'completed', 'abandoned', 'disqualified')),
    started_at timestamptz not null default now(),
    completed_at timestamptz,
    overall_score numeric(5,2),
    integrity_score numeric(5,2) default 100.0,
    proctoring_risk_score integer not null default 0,
    proctoring_severity text not null default 'SAFE'
        check (proctoring_severity in ('SAFE', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    ai_recommendation text
        check (ai_recommendation in ('Advance', 'Hold', 'Reject')),
    recruiter_override jsonb not null default '{}'::jsonb,
    recruiter_notes text,
    precheck_data jsonb not null default '{}'::jsonb,
    consent_at timestamptz,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

-- Ensure proctoring columns exist if table was already created
alter table public.hr_attempts
    add column if not exists proctoring_risk_score integer not null default 0,
    add column if not exists proctoring_severity text not null default 'SAFE'
        check (proctoring_severity in ('SAFE', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL'));

create index if not exists idx_hr_attempts_app on public.hr_attempts(application_id);
create index if not exists idx_hr_attempts_status on public.hr_attempts(status);
create index if not exists idx_hr_attempts_severity on public.hr_attempts(proctoring_severity);

-- ---------------------------------------------------------------------------
-- 2. hr_questions: Question bank for Round 3
-- ---------------------------------------------------------------------------
create table if not exists public.hr_questions (
    id text primary key,
    role_id uuid references public.job_roles(id) on delete set null,
    category text not null default 'behavioral'
        check (category in ('intro', 'behavioral', 'situational', 'culture', 'goals', 'practice')),
    prompt text not null,
    default_duration_sec integer not null default 90,
    rubric_criteria jsonb not null default '{}'::jsonb,
    order_index integer not null default 0,
    is_active boolean not null default true,
    created_at timestamptz not null default now()
);

create index if not exists idx_hr_questions_role on public.hr_questions(role_id, order_index);

-- ---------------------------------------------------------------------------
-- 3. hr_answers: Candidate per-question audio answers and evaluations
-- ---------------------------------------------------------------------------
create table if not exists public.hr_answers (
    id uuid primary key default gen_random_uuid(),
    attempt_id uuid not null references public.hr_attempts(id) on delete cascade,
    question_id text not null,
    audio_storage_path text,
    audio_duration_sec numeric(6,2),
    transcript text,
    scores jsonb not null default '{}'::jsonb,
    delivery_metrics jsonb not null default '{}'::jsonb,
    ai_reasoning text,
    started_at timestamptz,
    submitted_at timestamptz,
    created_at timestamptz not null default now(),
    unique (attempt_id, question_id)
);

create index if not exists idx_hr_answers_attempt on public.hr_answers(attempt_id);

-- ---------------------------------------------------------------------------
-- 4. proctor_events: In-browser proctoring detection events & evidence
-- ---------------------------------------------------------------------------
create table if not exists public.proctor_events (
    id uuid primary key default gen_random_uuid(),
    attempt_id uuid not null references public.hr_attempts(id) on delete cascade,
    question_id text,
    event_type text not null,
    severity text not null default 'LOW'
        check (severity in ('SAFE', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    duration_seconds numeric(7,2) not null default 0.0,
    confidence numeric(5,4) not null default 1.0,
    kind text not null default 'violation'
        check (kind in ('violation', 'interval', 'direct', 'system')),
    timestamp timestamptz not null default now(),
    offset_seconds numeric(7,2) not null default 0.0,
    metadata jsonb not null default '{}'::jsonb,
    snapshot_storage_path text,
    created_at timestamptz not null default now()
);

-- Ensure extended columns exist if table was already created
alter table public.proctor_events
    add column if not exists severity text not null default 'LOW',
    add column if not exists duration_seconds numeric(7,2) not null default 0.0,
    add column if not exists confidence numeric(5,4) not null default 1.0,
    add column if not exists kind text not null default 'violation',
    add column if not exists offset_seconds numeric(7,2) not null default 0.0,
    add column if not exists question_id text;

-- Align legacy installations (UUID question ids) with the semantic q0..q5 ids
-- used by the API and the candidate UI. Drop dependent FKs first so the type
-- change can be applied in any order relative to migration 005.
alter table public.hr_answers
    drop constraint if exists hr_answers_question_id_fkey;
alter table public.proctor_events
    drop constraint if exists proctor_events_question_id_fkey;

alter table public.hr_questions
    alter column id type text using id::text;
alter table public.hr_answers
    alter column question_id type text;
alter table public.proctor_events
    alter column question_id type text;

create index if not exists idx_proctor_events_attempt on public.proctor_events(attempt_id, timestamp asc);
create index if not exists idx_proctor_events_type on public.proctor_events(event_type);

-- ---------------------------------------------------------------------------
-- 5. media: Polymorphic storage tracker (audio, snapshot, future video)
-- ---------------------------------------------------------------------------
create table if not exists public.media (
    id uuid primary key default gen_random_uuid(),
    attempt_id uuid not null references public.hr_attempts(id) on delete cascade,
    answer_id uuid references public.hr_answers(id) on delete set null,
    media_type text not null
        check (media_type in ('audio', 'snapshot', 'video')),
    storage_path text not null,
    mime_type text,
    size_bytes bigint,
    created_at timestamptz not null default now()
);

create index if not exists idx_media_attempt on public.media(attempt_id, media_type);

-- ---------------------------------------------------------------------------
-- 6. Trigger for hr_attempts updated_at
-- ---------------------------------------------------------------------------
drop trigger if exists hr_attempts_set_updated_at on public.hr_attempts;
create trigger hr_attempts_set_updated_at
before update on public.hr_attempts
for each row execute function public.set_updated_at();

-- ---------------------------------------------------------------------------
-- 7. Seed standard HR questions if not already present
-- ---------------------------------------------------------------------------
-- Explicit ids keep the seed idempotent and match STANDARD_HR_QUESTIONS in
-- backend/routers/round3.py. Re-running the migration refreshes the prompt
-- text without creating duplicate questions.
insert into public.hr_questions (id, category, prompt, default_duration_sec, order_index, is_active)
values
    ('q0', 'practice', 'Please introduce yourself briefly and explain what excites you about this role. (Practice question - unscored)', 60, 0, true),
    ('q1', 'intro', 'Give a 90-second professional overview of your background, key strengths, and what sets you apart.', 90, 1, true),
    ('q2', 'behavioral', 'Describe a challenging project or conflict you faced in a team. What was the situation, your specific role, and the outcome?', 90, 2, true),
    ('q3', 'situational', 'Tell me about a time you had to deliver on tight deadlines with ambiguous requirements. How did you prioritize and execute?', 90, 3, true),
    ('q4', 'culture', 'Describe a situation where you made a mistake or experienced failure. What did you learn and how did you adapt?', 90, 4, true),
    ('q5', 'goals', 'Where do you see your career heading in the next 2-3 years, and how does this role align with your personal growth?', 90, 5, true)
on conflict (id) do update
set category = excluded.category,
    prompt = excluded.prompt,
    default_duration_sec = excluded.default_duration_sec,
    order_index = excluded.order_index,
    is_active = excluded.is_active;

-- ---------------------------------------------------------------------------
-- 8. Private storage buckets for interview audio and proctoring evidence
-- ---------------------------------------------------------------------------
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values
    (
        'hr-audio',
        'hr-audio',
        false,
        26214400,
        array[
            'audio/webm',
            'audio/webm;codecs=opus',
            'audio/mp4',
            'audio/mpeg',
            'audio/ogg',
            'audio/wav',
            'audio/x-m4a'
        ]
    ),
    (
        'hr-snapshots',
        'hr-snapshots',
        false,
        5242880,
        array['image/jpeg', 'image/png', 'image/webp']
    )
on conflict (id) do update
set public = false,
    file_size_limit = excluded.file_size_limit,
    allowed_mime_types = excluded.allowed_mime_types;


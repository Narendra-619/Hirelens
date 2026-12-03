-- Resume Screener Round 1 schema for Supabase Postgres
-- Run this once in Supabase Dashboard -> SQL Editor.

create extension if not exists pgcrypto;

-- ---------------------------------------------------------------------------
-- Core tables
-- ---------------------------------------------------------------------------

create table if not exists public.profiles (
    id uuid primary key references auth.users(id) on delete cascade,
    email text not null unique,
    full_name text,
    role text not null default 'candidate'
        check (role in ('candidate', 'recruiter', 'admin')),
    is_active boolean not null default true,
    must_change_password boolean not null default false,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create table if not exists public.job_roles (
    id uuid primary key default gen_random_uuid(),
    slug text not null unique,
    title text not null,
    description text,
    skills_required jsonb not null default '[]'::jsonb,
    min_experience integer not null default 2,
    education_required jsonb not null default '{"degree":"B.Tech","branch":["CSE","IT"]}'::jsonb,
    is_active boolean not null default true,
    created_at timestamptz not null default now()
);

create table if not exists public.applications (
    id uuid primary key default gen_random_uuid(),
    candidate_id uuid not null references public.profiles(id) on delete cascade,
    job_role_id uuid not null references public.job_roles(id),
    decision_status text not null default 'Submitted'
        check (decision_status in ('Submitted', 'Shortlisted', 'On Hold', 'Rejected', 'Withdrawn')),
    current_stage text not null default 'ATS'
        check (current_stage in ('ATS', 'Technical Quiz', 'Interview', 'Offer', 'Closed')),
    current_round_number integer not null default 1,
    overall_score numeric(5,2),
    ai_score numeric(5,2),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    withdrawn_at timestamptz,
    deleted_at timestamptz
);

create table if not exists public.resumes (
    id uuid primary key default gen_random_uuid(),
    application_id uuid not null unique references public.applications(id) on delete cascade,
    storage_path text not null,
    original_filename text not null,
    mime_type text,
    size_bytes bigint,
    sha256 text,
    uploaded_at timestamptz not null default now()
);

create table if not exists public.resume_analyses (
    id uuid primary key default gen_random_uuid(),
    application_id uuid not null unique references public.applications(id) on delete cascade,
    ats_score numeric(5,2),
    ai_score numeric(5,2),
    skills_score numeric(5,2),
    experience_score numeric(5,2),
    education_score numeric(5,2),
    projects_score numeric(5,2),
    presentation_score numeric(5,2),
    matched_skills jsonb not null default '[]'::jsonb,
    missing_skills jsonb not null default '[]'::jsonb,
    strengths jsonb not null default '[]'::jsonb,
    weaknesses jsonb not null default '[]'::jsonb,
    improvements jsonb not null default '[]'::jsonb,
    candidate_feedback jsonb not null default '{}'::jsonb,
    recommendation text,
    recommendation_reasoning text,
    final_report jsonb not null default '{}'::jsonb,
    ai_succeeded boolean not null default false,
    ai_model text,
    prompt_version text,
    rule_version text,
    raw_ai jsonb,
    created_at timestamptz not null default now()
);

create table if not exists public.application_rounds (
    id uuid primary key default gen_random_uuid(),
    application_id uuid not null references public.applications(id) on delete cascade,
    round_number integer not null,
    round_type text not null
        check (round_type in ('ATS', 'Technical Quiz', 'Technical Interview', 'HR Interview', 'Offer')),
    round_status text not null default 'Pending'
        check (round_status in ('Pending', 'In Progress', 'Passed', 'Failed', 'Skipped')),
    score numeric(5,2),
    pass_mark numeric(5,2),
    details jsonb not null default '{}'::jsonb,
    started_at timestamptz,
    completed_at timestamptz,
    created_at timestamptz not null default now(),
    unique (application_id, round_number)
);

create table if not exists public.application_events (
    id uuid primary key default gen_random_uuid(),
    application_id uuid not null references public.applications(id) on delete cascade,
    actor_id uuid references public.profiles(id) on delete set null,
    action text not null,
    from_status text,
    to_status text,
    metadata jsonb not null default '{}'::jsonb,
    ip_address inet,
    created_at timestamptz not null default now()
);

create table if not exists public.recruiter_notes (
    id uuid primary key default gen_random_uuid(),
    application_id uuid not null references public.applications(id) on delete cascade,
    recruiter_id uuid not null references public.profiles(id) on delete cascade,
    note text not null,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

-- ---------------------------------------------------------------------------
-- Indexes
-- ---------------------------------------------------------------------------

create index if not exists idx_applications_candidate on public.applications(candidate_id);
create index if not exists idx_applications_role on public.applications(job_role_id);
create index if not exists idx_applications_ranking on public.applications(decision_status, overall_score desc);
create index if not exists idx_applications_stage on public.applications(current_stage);
create unique index if not exists idx_applications_one_active
    on public.applications(candidate_id, job_role_id)
    where deleted_at is null and decision_status <> 'Withdrawn';
create index if not exists idx_rounds_application on public.application_rounds(application_id, round_number);
create index if not exists idx_events_application on public.application_events(application_id, created_at desc);
create index if not exists idx_notes_application on public.recruiter_notes(application_id, created_at desc);

-- ---------------------------------------------------------------------------
-- Updated-at helper
-- ---------------------------------------------------------------------------

create or replace function public.set_updated_at()
returns trigger
language plpgsql
as $$
begin
    new.updated_at = now();
    return new;
end;
$$;

drop trigger if exists profiles_set_updated_at on public.profiles;
create trigger profiles_set_updated_at
before update on public.profiles
for each row execute function public.set_updated_at();

drop trigger if exists applications_set_updated_at on public.applications;
create trigger applications_set_updated_at
before update on public.applications
for each row execute function public.set_updated_at();

drop trigger if exists notes_set_updated_at on public.recruiter_notes;
create trigger notes_set_updated_at
before update on public.recruiter_notes
for each row execute function public.set_updated_at();

-- ---------------------------------------------------------------------------
-- Auth -> profile trigger (always creates a candidate; roles are elevated
-- only by the backend service role / admin endpoint).
-- ---------------------------------------------------------------------------

create or replace function public.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = public
as $$
begin
    insert into public.profiles (id, email, full_name, role)
    values (
        new.id,
        new.email,
        coalesce(new.raw_user_meta_data->>'full_name', split_part(new.email, '@', 1)),
        'candidate'
    )
    on conflict (id) do nothing;
    return new;
end;
$$;

drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
after insert on auth.users
for each row execute function public.handle_new_user();

-- ---------------------------------------------------------------------------
-- RLS helpers
-- ---------------------------------------------------------------------------

create or replace function public.current_user_role()
returns text
language sql
stable
security definer
set search_path = public
as $$
    select role from public.profiles where id = auth.uid();
$$;

create or replace function public.owns_application(app_id uuid)
returns boolean
language sql
stable
security definer
set search_path = public
as $$
    select exists (
        select 1 from public.applications
        where id = app_id and candidate_id = auth.uid()
    );
$$;

-- ---------------------------------------------------------------------------
-- RLS policies (defense in depth; the FastAPI backend uses the service role)
-- ---------------------------------------------------------------------------

alter table public.profiles enable row level security;
alter table public.job_roles enable row level security;
alter table public.applications enable row level security;
alter table public.resumes enable row level security;
alter table public.resume_analyses enable row level security;
alter table public.application_rounds enable row level security;
alter table public.application_events enable row level security;
alter table public.recruiter_notes enable row level security;

drop policy if exists profiles_select on public.profiles;
create policy profiles_select on public.profiles
for select using (
    id = auth.uid() or public.current_user_role() in ('recruiter', 'admin')
);

drop policy if exists job_roles_select on public.job_roles;
create policy job_roles_select on public.job_roles
for select using (auth.role() = 'authenticated');

drop policy if exists applications_select on public.applications;
create policy applications_select on public.applications
for select using (
    candidate_id = auth.uid() or public.current_user_role() in ('recruiter', 'admin')
);

drop policy if exists resumes_select on public.resumes;
create policy resumes_select on public.resumes
for select using (
    public.owns_application(application_id) or public.current_user_role() in ('recruiter', 'admin')
);

drop policy if exists analyses_select on public.resume_analyses;
create policy analyses_select on public.resume_analyses
for select using (
    public.owns_application(application_id) or public.current_user_role() in ('recruiter', 'admin')
);

drop policy if exists rounds_select on public.application_rounds;
create policy rounds_select on public.application_rounds
for select using (
    public.owns_application(application_id) or public.current_user_role() in ('recruiter', 'admin')
);

drop policy if exists events_select on public.application_events;
create policy events_select on public.application_events
for select using (
    public.owns_application(application_id) or public.current_user_role() in ('recruiter', 'admin')
);

drop policy if exists notes_select on public.recruiter_notes;
create policy notes_select on public.recruiter_notes
for select using (public.current_user_role() in ('recruiter', 'admin'));

-- ---------------------------------------------------------------------------
-- Private resume bucket
-- ---------------------------------------------------------------------------

insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values (
    'resumes',
    'resumes',
    false,
    10485760,
    array[
        'application/pdf',
        'text/plain',
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
    ]
)
on conflict (id) do update
set public = false,
    file_size_limit = excluded.file_size_limit,
    allowed_mime_types = excluded.allowed_mime_types;

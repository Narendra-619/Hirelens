-- 005_security_and_constraints.sql
-- Migration 005: Expand round_status constraint, support flexible question IDs, and enforce RLS policies

-- 1. Expand application_rounds check constraint to support 'Under Review' and 'Completed'
alter table public.application_rounds
    drop constraint if exists application_rounds_round_status_check;

alter table public.application_rounds
    add constraint application_rounds_round_status_check
    check (round_status in ('Pending', 'In Progress', 'Passed', 'Failed', 'Skipped', 'Under Review', 'Completed'));

-- 2. Allow flexible question identifiers (UUID or semantic 'q0', 'q1') in hr_answers and proctor_events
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

-- 3. Enable Row-Level Security (RLS) on proctoring & HR assessment tables
alter table public.hr_attempts enable row level security;
alter table public.hr_questions enable row level security;
alter table public.hr_answers enable row level security;
alter table public.proctor_events enable row level security;
alter table public.media enable row level security;

-- 4. RLS Policies: hr_questions (readable by all authenticated candidates & recruiters)
drop policy if exists "hr_questions_authenticated_select" on public.hr_questions;
create policy "hr_questions_authenticated_select" on public.hr_questions
    for select to authenticated using (is_active = true);

-- 5. RLS Policies: hr_attempts
-- Candidate can access attempts belonging to their own application; Recruiters/Admins can access all
drop policy if exists "hr_attempts_candidate_access" on public.hr_attempts;
create policy "hr_attempts_candidate_access" on public.hr_attempts
    for select to authenticated
    using (
        exists (
            select 1 from public.applications a
            where a.id = hr_attempts.application_id
            and (a.candidate_id = auth.uid() or exists (
                select 1 from public.profiles p
                where p.id = auth.uid() and p.role in ('recruiter', 'admin')
            ))
        )
    );

-- 6. RLS Policies: hr_answers
drop policy if exists "hr_answers_attempt_access" on public.hr_answers;
create policy "hr_answers_attempt_access" on public.hr_answers
    for select to authenticated
    using (
        exists (
            select 1 from public.hr_attempts att
            join public.applications a on a.id = att.application_id
            where att.id = hr_answers.attempt_id
            and (a.candidate_id = auth.uid() or exists (
                select 1 from public.profiles p
                where p.id = auth.uid() and p.role in ('recruiter', 'admin')
            ))
        )
    );

-- 7. RLS Policies: proctor_events
drop policy if exists "proctor_events_attempt_access" on public.proctor_events;
create policy "proctor_events_attempt_access" on public.proctor_events
    for select to authenticated
    using (
        exists (
            select 1 from public.hr_attempts att
            join public.applications a on a.id = att.application_id
            where att.id = proctor_events.attempt_id
            and (a.candidate_id = auth.uid() or exists (
                select 1 from public.profiles p
                where p.id = auth.uid() and p.role in ('recruiter', 'admin')
            ))
        )
    );

-- 8. RLS Policies: media
drop policy if exists "media_attempt_access" on public.media;
create policy "media_attempt_access" on public.media
    for select to authenticated
    using (
        exists (
            select 1 from public.hr_attempts att
            join public.applications a on a.id = att.application_id
            where att.id = media.attempt_id
            and (a.candidate_id = auth.uid() or exists (
                select 1 from public.profiles p
                where p.id = auth.uid() and p.role in ('recruiter', 'admin')
            ))
        )
    );

-- 9. Prevent duplicate applications under concurrency (Partial Unique Index)
create unique index if not exists idx_active_app_candidate_role
    on public.applications (candidate_id, job_role_id)
    where deleted_at is null and decision_status <> 'Withdrawn';

-- 10. Index HR questions by prompt/role for lookups. Question ids are the
-- canonical key (q0..q5), so this is intentionally non-unique: legacy rows
-- with UUID ids and the same prompt must not break migration re-runs.
create index if not exists idx_hr_questions_prompt_role
    on public.hr_questions (prompt, role_id);


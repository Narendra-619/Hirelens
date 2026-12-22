-- 011_rls_client_lockdown.sql
-- Migration 011: Lock down client-role access to application data.
--
-- The FastAPI backend is the only data access layer and uses the Supabase
-- service-role key. The browser never queries these tables directly. Revoke
-- table privileges and replace the old permissive preview policies with
-- restrictive deny policies for anon/authenticated so a candidate can never
-- read answer keys/rubrics/proctoring data or change their own profile role or
-- application status even if a broad dashboard policy is later added.

-- ---------------------------------------------------------------------------
-- 1. Revoke table privileges from client roles. The service role bypasses RLS
--    and retains its backend privileges.
-- ---------------------------------------------------------------------------
revoke all on table public.profiles from anon, authenticated;
revoke all on table public.job_roles from anon, authenticated;
revoke all on table public.applications from anon, authenticated;
revoke all on table public.resumes from anon, authenticated;
revoke all on table public.resume_analyses from anon, authenticated;
revoke all on table public.application_rounds from anon, authenticated;
revoke all on table public.application_events from anon, authenticated;
revoke all on table public.recruiter_notes from anon, authenticated;
revoke all on table public.signup_otps from anon, authenticated;
revoke all on table public.hr_attempts from anon, authenticated;
revoke all on table public.hr_questions from anon, authenticated;
revoke all on table public.hr_answers from anon, authenticated;
revoke all on table public.proctor_events from anon, authenticated;
revoke all on table public.media from anon, authenticated;

-- ---------------------------------------------------------------------------
-- 2. Drop the previous permissive read policies on public tables.
-- ---------------------------------------------------------------------------
drop policy if exists profiles_select on public.profiles;
drop policy if exists job_roles_select on public.job_roles;
drop policy if exists applications_select on public.applications;
drop policy if exists resumes_select on public.resumes;
drop policy if exists analyses_select on public.resume_analyses;
drop policy if exists rounds_select on public.application_rounds;
drop policy if exists events_select on public.application_events;
drop policy if exists notes_select on public.recruiter_notes;
drop policy if exists hr_questions_authenticated_select on public.hr_questions;
drop policy if exists hr_attempts_candidate_access on public.hr_attempts;
drop policy if exists hr_answers_attempt_access on public.hr_answers;
drop policy if exists proctor_events_attempt_access on public.proctor_events;
drop policy if exists media_attempt_access on public.media;

-- ---------------------------------------------------------------------------
-- 3. Restrictive deny policies on every application table. Restrictive
--    policies are ANDed with any permissive policy, so even a later broad
--    policy cannot grant client read or write access.
-- ---------------------------------------------------------------------------
drop policy if exists client_access_denied on public.profiles;
create policy client_access_denied on public.profiles
    as restrictive
    for all
    to anon, authenticated
    using (false)
    with check (false);

drop policy if exists client_access_denied on public.job_roles;
create policy client_access_denied on public.job_roles
    as restrictive
    for all
    to anon, authenticated
    using (false)
    with check (false);

drop policy if exists client_access_denied on public.applications;
create policy client_access_denied on public.applications
    as restrictive
    for all
    to anon, authenticated
    using (false)
    with check (false);

drop policy if exists client_access_denied on public.resumes;
create policy client_access_denied on public.resumes
    as restrictive
    for all
    to anon, authenticated
    using (false)
    with check (false);

drop policy if exists client_access_denied on public.resume_analyses;
create policy client_access_denied on public.resume_analyses
    as restrictive
    for all
    to anon, authenticated
    using (false)
    with check (false);

drop policy if exists client_access_denied on public.application_rounds;
create policy client_access_denied on public.application_rounds
    as restrictive
    for all
    to anon, authenticated
    using (false)
    with check (false);

drop policy if exists client_access_denied on public.application_events;
create policy client_access_denied on public.application_events
    as restrictive
    for all
    to anon, authenticated
    using (false)
    with check (false);

drop policy if exists client_access_denied on public.recruiter_notes;
create policy client_access_denied on public.recruiter_notes
    as restrictive
    for all
    to anon, authenticated
    using (false)
    with check (false);

drop policy if exists client_access_denied on public.signup_otps;
create policy client_access_denied on public.signup_otps
    as restrictive
    for all
    to anon, authenticated
    using (false)
    with check (false);

drop policy if exists client_access_denied on public.hr_attempts;
create policy client_access_denied on public.hr_attempts
    as restrictive
    for all
    to anon, authenticated
    using (false)
    with check (false);

drop policy if exists client_access_denied on public.hr_questions;
create policy client_access_denied on public.hr_questions
    as restrictive
    for all
    to anon, authenticated
    using (false)
    with check (false);

drop policy if exists client_access_denied on public.hr_answers;
create policy client_access_denied on public.hr_answers
    as restrictive
    for all
    to anon, authenticated
    using (false)
    with check (false);

drop policy if exists client_access_denied on public.proctor_events;
create policy client_access_denied on public.proctor_events
    as restrictive
    for all
    to anon, authenticated
    using (false)
    with check (false);

drop policy if exists client_access_denied on public.media;
create policy client_access_denied on public.media
    as restrictive
    for all
    to anon, authenticated
    using (false)
    with check (false);

-- ---------------------------------------------------------------------------
-- 4. Storage objects: media buckets are backend/service-role only. Deny all
--    client access as an additional restrictive policy alongside 010.
-- ---------------------------------------------------------------------------
drop policy if exists client_storage_denied on storage.objects;
create policy client_storage_denied on storage.objects
    as restrictive
    for all
    to anon, authenticated
    using (false)
    with check (false);

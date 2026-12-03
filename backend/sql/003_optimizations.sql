-- 003_optimizations.sql: Performance Indexes for Resume Screener
-- Apply this script in Supabase Dashboard -> SQL Editor to accelerate candidate queries and dashboard filters.

create index if not exists idx_applications_candidate_created
    on public.applications (candidate_id, created_at desc);

create index if not exists idx_application_rounds_app_round
    on public.application_rounds (application_id, round_number);

create index if not exists idx_applications_job_role_stage
    on public.applications (job_role_id, current_stage, decision_status);

create index if not exists idx_application_events_app_created
    on public.application_events (application_id, created_at desc);

create index if not exists idx_recruiter_notes_app_created
    on public.recruiter_notes (application_id, created_at desc);


-- Optional enrichment for the v4 scoring model.
-- The application works without these columns by using the existing JSONB
-- fields. Apply this in Supabase Dashboard -> SQL Editor when convenient.

alter table public.job_roles
    add column if not exists skills_preferred jsonb not null default '[]'::jsonb,
    add column if not exists responsibilities jsonb not null default '[]'::jsonb,
    add column if not exists keywords jsonb not null default '[]'::jsonb,
    add column if not exists employment_type text,
    add column if not exists job_domain text;

alter table public.resume_analyses
    add column if not exists evidence jsonb not null default '{}'::jsonb,
    add column if not exists scoring_config_version text;

create index if not exists idx_resume_analyses_band
    on public.resume_analyses ((candidate_feedback ->> 'ats_band'));

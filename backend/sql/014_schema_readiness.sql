-- 014_schema_readiness.sql
-- Migration 014: Deployment readiness probe for required migrations.
--
-- /health/ready calls schema_readiness_probe() and refuses traffic unless all
-- required migrations (001, 004..013) and their key constraints/RPCs are
-- present. 002_scoring and 003_optimizations are optional enrichment and are
-- reported separately without blocking readiness.
--
-- The historical 009_round3_phase2_hardening.sql file is not required to be
-- applied as a migration: its schema pieces are recreated idempotently by 012.
-- Any one-off data repair from 009 lives in backend/repairs/.

create or replace function public.schema_readiness_probe()
returns jsonb
language plpgsql
stable
security invoker
set search_path = public
as $$
declare
  v_required jsonb;
  v_optional jsonb;
  v_ready boolean;
begin
  v_optional := jsonb_build_object(
    '002_scoring',
      exists (
        select 1
        from information_schema.columns
        where table_schema = 'public'
          and table_name = 'resume_analyses'
          and column_name = 'evidence'
      ),
    '003_optimizations',
      to_regclass('public.idx_application_rounds_app_round') is not null
  );

  v_required := jsonb_build_object(
    '001_schema',
      to_regclass('public.profiles') is not null
      and to_regclass('public.applications') is not null
      and to_regclass('public.application_rounds') is not null,
    '004_round3_proctoring',
      to_regclass('public.hr_attempts') is not null
      and to_regclass('public.hr_questions') is not null
      and to_regclass('public.hr_answers') is not null
      and to_regclass('public.proctor_events') is not null
      and to_regclass('public.media') is not null,
    '005_security_and_constraints',
      coalesce(
        (
          select relrowsecurity
          from pg_class c
          join pg_namespace n on n.oid = c.relnamespace
          where n.nspname = 'public'
            and c.relname = 'hr_attempts'
        ),
        false
      )
      and exists (
        select 1
        from pg_constraint
        where conname = 'application_rounds_round_status_check'
          and pg_get_constraintdef(oid) like '%Under Review%'
      ),
    '006_round3_question_bank',
      to_regclass('public.idx_hr_questions_category') is not null,
    '007_signup_otps',
      to_regclass('public.signup_otps') is not null,
    '008_round3_attempt_uniqueness',
      to_regclass('public.uq_hr_attempts_one_in_progress') is not null,
    '009_round3_phase2_hardening',
      to_regprocedure('public.round3_merge_answer(uuid,text,jsonb)') is not null,
    '010_round3_storage_policies',
      exists (
        select 1
        from pg_policies
        where schemaname = 'storage'
          and tablename = 'objects'
          and policyname = 'interview_media_service_role_only'
      ),
    '011_rls_client_lockdown',
      exists (
        select 1
        from pg_policies
        where schemaname = 'public'
          and tablename = 'profiles'
          and policyname = 'client_access_denied'
          and permissive = 'RESTRICTIVE'
      ),
    '012_round3_atomic_state',
      to_regprocedure('public.round3_apply_state(uuid,uuid,jsonb,jsonb,text[],jsonb,jsonb,boolean)') is not null
      and exists (
        select 1
        from pg_constraint
        where conname = 'hr_answers_attempt_id_question_id_key'
      ),
    '013_atomic_round2_and_delete',
      to_regprocedure('public.round2_submit_atomic(uuid,jsonb,jsonb,jsonb,jsonb)') is not null
      and to_regprocedure('public.delete_application_atomic(uuid)') is not null
  );

  select coalesce(bool_and((value #>> '{}')::boolean), false)
    into v_ready
    from jsonb_each(v_required);

  return jsonb_build_object(
    'ready', v_ready,
    'required', v_required,
    'optional', v_optional
  );
end;
$$;

revoke all on function public.schema_readiness_probe() from public;
revoke all on function public.schema_readiness_probe() from anon, authenticated;
grant execute on function public.schema_readiness_probe() to service_role;

notify pgrst, 'reload schema';

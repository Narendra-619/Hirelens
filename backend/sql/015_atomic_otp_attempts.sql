-- 015_atomic_otp_attempts.sql
-- Migration 015: Atomic signup OTP verification & attempt counting.
--
-- Replaces read-modify-write attempt counting across API workers with a single
-- row-locked transaction against public.signup_otps so concurrent guesses can
-- never race past MAX_VERIFY_ATTEMPTS and expired/locked codes are pruned
-- atomically. Also updates schema_readiness_probe() to require 015.

create or replace function public.verify_signup_otp_attempt(
    p_email text,
    p_code_hash text,
    p_now timestamptz default now(),
    p_max_attempts integer default 5
)
returns jsonb
language plpgsql
security invoker
set search_path = public
as $$
declare
    v_email text := lower(btrim(coalesce(p_email, '')));
    v_now timestamptz := coalesce(p_now, now());
    v_max integer := greatest(1, coalesce(p_max_attempts, 5));
    v_row public.signup_otps%rowtype;
    v_next_attempts integer;
    v_matches boolean := false;
    v_expected text;
    v_actual text;
    v_diff integer := 0;
    i integer;
begin
    if v_email = '' or coalesce(p_code_hash, '') = '' then
        return jsonb_build_object('status', 'missing');
    end if;

    select *
      into v_row
      from public.signup_otps
     where email = v_email
     for update;

    if not found then
        return jsonb_build_object('status', 'missing');
    end if;

    if v_now > v_row.expires_at then
        delete from public.signup_otps where email = v_email;
        return jsonb_build_object('status', 'expired');
    end if;

    if coalesce(v_row.attempts, 0) >= v_max then
        delete from public.signup_otps where email = v_email;
        return jsonb_build_object('status', 'locked', 'attempts', v_row.attempts);
    end if;

    v_expected := coalesce(v_row.code_hash, '');
    v_actual := coalesce(p_code_hash, '');
    if char_length(v_expected) > 0 and char_length(v_expected) = char_length(v_actual) then
        for i in 1..char_length(v_expected) loop
            if substr(v_expected, i, 1) <> substr(v_actual, i, 1) then
                v_diff := v_diff + 1;
            end if;
        end loop;
        v_matches := (v_diff = 0);
    end if;

    if not v_matches then
        v_next_attempts := least(v_max, coalesce(v_row.attempts, 0) + 1);
        update public.signup_otps
           set attempts = v_next_attempts
         where email = v_email;

        return jsonb_build_object(
            'status', 'mismatch',
            'attempts', v_next_attempts,
            'remaining', greatest(0, v_max - v_next_attempts)
        );
    end if;

    return jsonb_build_object(
        'status', 'matched',
        'full_name', coalesce(v_row.full_name, ''),
        'attempts', coalesce(v_row.attempts, 0)
    );
end;
$$;

revoke all on function public.verify_signup_otp_attempt(text, text, timestamptz, integer) from public;
revoke all on function public.verify_signup_otp_attempt(text, text, timestamptz, integer) from anon, authenticated;
grant execute on function public.verify_signup_otp_attempt(text, text, timestamptz, integer) to service_role;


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
      and to_regprocedure('public.delete_application_atomic(uuid)') is not null,
    '015_atomic_otp_attempts',
      to_regprocedure('public.verify_signup_otp_attempt(text,text,timestamptz,integer)') is not null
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

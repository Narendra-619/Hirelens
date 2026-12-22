-- 012_round3_atomic_state.sql
-- Migration 012: Atomic Round 3 state updates without answer clobbering.
--
-- Submit and finalization must persist round/attempt metadata atomically with
-- any answer patches under one row lock. They must never write a stale full
-- details.answers map back over a concurrent worker evaluation.
--
-- This migration is self-contained for fresh installs: it ensures the
-- hr_answers uniqueness constraint and the round3_merge_answer RPC exist even
-- when the historical 009 file is skipped.

-- ---------------------------------------------------------------------------
-- 1. Ensure unique (attempt_id, question_id) on hr_answers.
-- ---------------------------------------------------------------------------
do $$
begin
  if exists (
    select 1
    from public.hr_answers
    group by attempt_id, question_id
    having count(*) > 1
  ) then
    raise exception 'hr_answers has duplicate (attempt_id, question_id) pairs; resolve manually before adding the unique constraint';
  end if;

  if not exists (
    select 1
    from pg_constraint c
    join pg_class t on t.oid = c.conrelid
    join pg_namespace n on n.oid = t.relnamespace
    where n.nspname = 'public'
      and t.relname = 'hr_answers'
      and c.contype = 'u'
      and (
        select array_agg(a.attname order by a.attname)
        from unnest(c.conkey) as k(attnum)
        join pg_attribute a
          on a.attrelid = c.conrelid
         and a.attnum = k.attnum
      ) = array['attempt_id', 'question_id']::name[]
  ) then
    alter table public.hr_answers
      add constraint hr_answers_attempt_id_question_id_key
      unique (attempt_id, question_id);
  end if;
end $$;

-- ---------------------------------------------------------------------------
-- 2. Atomic single-answer merge (also provided by 009; recreated for fresh
--    installs that run this file without 009).
-- ---------------------------------------------------------------------------
create or replace function public.round3_merge_answer(
  p_application_id uuid,
  p_question_id text,
  p_answer jsonb
)
returns jsonb
language plpgsql
security invoker
set search_path = public
as $$
declare
  v_details jsonb;
  v_answers jsonb;
begin
  select coalesce(details, '{}'::jsonb)
    into v_details
    from public.application_rounds
   where application_id = p_application_id
     and round_number = 3
   for update;

  if not found then
    raise exception 'Round 3 row not found for application %', p_application_id
      using errcode = 'P0002';
  end if;

  v_answers := coalesce(v_details -> 'answers', '{}'::jsonb);
  v_answers := jsonb_set(
    v_answers,
    array[p_question_id],
    coalesce(p_answer, '{}'::jsonb),
    true
  );
  v_details := jsonb_set(v_details, '{answers}', v_answers, true);

  if not (v_details ? 'started_at') then
    v_details := jsonb_set(v_details, '{started_at}', to_jsonb(now()), true);
  end if;

  update public.application_rounds
     set details = v_details
   where application_id = p_application_id
     and round_number = 3;

  return v_details;
end;
$$;

revoke all on function public.round3_merge_answer(uuid, text, jsonb) from public;
revoke all on function public.round3_merge_answer(uuid, text, jsonb) from anon, authenticated;
grant execute on function public.round3_merge_answer(uuid, text, jsonb) to service_role;

-- ---------------------------------------------------------------------------
-- 3. Atomic submit/finalize state update.
--    Locks the Round 3 row FOR UPDATE, applies answer patches only for the
--    questions supplied in p_answer_updates (never a full stale answers map),
--    merges metadata patch/removals, updates the round and hr_attempts rows,
--    and optionally keeps the application in the Interview stage.
-- ---------------------------------------------------------------------------
create or replace function public.round3_apply_state(
  p_application_id uuid,
  p_attempt_id uuid default null,
  p_answer_updates jsonb default '{}'::jsonb,
  p_details_patch jsonb default '{}'::jsonb,
  p_remove_keys text[] default '{}'::text[],
  p_round_patch jsonb default '{}'::jsonb,
  p_attempt_patch jsonb default '{}'::jsonb,
  p_keep_interview_stage boolean default false
)
returns jsonb
language plpgsql
security invoker
set search_path = public
as $$
declare
  v_details jsonb;
  v_answers jsonb;
  v_key text;
  v_updates jsonb := coalesce(p_answer_updates, '{}'::jsonb);
  v_patch jsonb := coalesce(p_details_patch, '{}'::jsonb);
  v_round jsonb := coalesce(p_round_patch, '{}'::jsonb);
  v_attempt jsonb := coalesce(p_attempt_patch, '{}'::jsonb);
begin
  select coalesce(details, '{}'::jsonb)
    into v_details
    from public.application_rounds
   where application_id = p_application_id
     and round_number = 3
   for update;

  if not found then
    raise exception 'Round 3 row not found for application %', p_application_id
      using errcode = 'P0002';
  end if;

  v_answers := coalesce(v_details -> 'answers', '{}'::jsonb);
  if jsonb_typeof(v_answers) <> 'object' then
    v_answers := '{}'::jsonb;
  end if;

  if jsonb_typeof(v_updates) = 'object' then
    for v_key in select jsonb_object_keys(v_updates) loop
      v_answers := jsonb_set(
        v_answers,
        array[v_key],
        coalesce(v_updates -> v_key, '{}'::jsonb),
        true
      );
    end loop;
  end if;

  v_details := jsonb_set(v_details, '{answers}', v_answers, true);

  if jsonb_typeof(v_patch) = 'object' then
    v_details := v_details || (v_patch - 'answers');
  end if;

  if p_remove_keys is not null and array_length(p_remove_keys, 1) is not null then
    v_details := v_details - p_remove_keys;
  end if;

  update public.application_rounds
     set details = v_details,
         round_status = case
           when nullif(v_round ->> 'round_status', '') is not null
             then v_round ->> 'round_status'
           else round_status
         end,
         score = case
           when v_round ? 'score'
             then nullif(v_round ->> 'score', '')::numeric
           else score
         end,
         completed_at = case
           when v_round ? 'completed_at'
             then nullif(v_round ->> 'completed_at', '')::timestamptz
           else completed_at
         end
   where application_id = p_application_id
     and round_number = 3;

  if p_attempt_id is not null
     and jsonb_typeof(v_attempt) = 'object'
     and v_attempt <> '{}'::jsonb then
    update public.hr_attempts
       set status = coalesce(nullif(v_attempt ->> 'status', ''), status),
           completed_at = case
             when v_attempt ? 'completed_at'
               then nullif(v_attempt ->> 'completed_at', '')::timestamptz
             else completed_at
           end,
           overall_score = case
             when v_attempt ? 'overall_score'
               then nullif(v_attempt ->> 'overall_score', '')::numeric
             else overall_score
           end,
           proctoring_risk_score = coalesce(
             nullif(v_attempt ->> 'proctoring_risk_score', '')::integer,
             proctoring_risk_score
           ),
           proctoring_severity = coalesce(
             nullif(v_attempt ->> 'proctoring_severity', ''),
             proctoring_severity
           ),
           ai_recommendation = coalesce(
             nullif(v_attempt ->> 'ai_recommendation', ''),
             ai_recommendation
           ),
           precheck_data = case
             when v_attempt ? 'precheck_data'
               then coalesce(v_attempt -> 'precheck_data', '{}'::jsonb)
             else precheck_data
           end,
           consent_at = case
             when v_attempt ? 'consent_at'
               then nullif(v_attempt ->> 'consent_at', '')::timestamptz
             else consent_at
           end,
           updated_at = coalesce(
             nullif(v_attempt ->> 'updated_at', '')::timestamptz,
             now()
           )
     where id = p_attempt_id;
  end if;

  if coalesce(p_keep_interview_stage, false) then
    update public.applications
       set current_stage = 'Interview',
           updated_at = now()
     where id = p_application_id
       and coalesce(current_stage, '') not in ('Offer', 'Closed');
  end if;

  return v_details;
end;
$$;

revoke all on function public.round3_apply_state(uuid, uuid, jsonb, jsonb, text[], jsonb, jsonb, boolean) from public;
revoke all on function public.round3_apply_state(uuid, uuid, jsonb, jsonb, text[], jsonb, jsonb, boolean) from anon, authenticated;
grant execute on function public.round3_apply_state(uuid, uuid, jsonb, jsonb, text[], jsonb, jsonb, boolean) to service_role;

notify pgrst, 'reload schema';

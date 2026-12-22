-- 013_atomic_round2_and_delete.sql
-- Migration 013: Transactional Round 2 submit and application deletion.
--
-- Round 2 submission previously wrote application_rounds, applications and
-- application_events in separate PostgREST calls; a partial failure could leave
-- a scored round with no event/status or an auto-disqualification without its
-- audit event. The RPC below commits all of those rows in one transaction.
--
-- Application deletion likewise now commits the database deletes in one
-- transaction before the caller deletes storage objects best-effort.

-- ---------------------------------------------------------------------------
-- 1. Atomic Round 2 submission.
-- ---------------------------------------------------------------------------
create or replace function public.round2_submit_atomic(
  p_application_id uuid,
  p_round2 jsonb,
  p_application_patch jsonb default '{}'::jsonb,
  p_round3 jsonb default null,
  p_events jsonb default '[]'::jsonb
)
returns jsonb
language plpgsql
security invoker
set search_path = public
as $$
declare
  v_exists boolean;
  v_round2 jsonb := coalesce(p_round2, '{}'::jsonb);
  v_patch jsonb := coalesce(p_application_patch, '{}'::jsonb);
  v_event jsonb;
begin
  select true
    into v_exists
    from public.applications
   where id = p_application_id
   for update;

  if not coalesce(v_exists, false) then
    raise exception 'Application % not found', p_application_id
      using errcode = 'P0002';
  end if;

  insert into public.application_rounds (
    application_id,
    round_number,
    round_type,
    round_status,
    score,
    pass_mark,
    completed_at,
    details
  )
  values (
    p_application_id,
    2,
    coalesce(v_round2 ->> 'round_type', 'Technical Quiz'),
    coalesce(v_round2 ->> 'round_status', 'In Progress'),
    nullif(v_round2 ->> 'score', '')::numeric,
    nullif(v_round2 ->> 'pass_mark', '')::numeric,
    nullif(v_round2 ->> 'completed_at', '')::timestamptz,
    coalesce(v_round2 -> 'details', '{}'::jsonb)
  )
  on conflict (application_id, round_number) do update
    set round_type = excluded.round_type,
        round_status = excluded.round_status,
        score = excluded.score,
        pass_mark = excluded.pass_mark,
        completed_at = excluded.completed_at,
        details = excluded.details;

  if v_patch <> '{}'::jsonb then
    update public.applications
       set current_stage = coalesce(
             nullif(v_patch ->> 'current_stage', ''),
             current_stage
           ),
           decision_status = coalesce(
             nullif(v_patch ->> 'decision_status', ''),
             decision_status
           ),
           current_round_number = coalesce(
             nullif(v_patch ->> 'current_round_number', '')::integer,
             current_round_number
           ),
           updated_at = coalesce(
             nullif(v_patch ->> 'updated_at', '')::timestamptz,
             updated_at
           )
     where id = p_application_id;
  end if;

  if p_round3 is not null
     and jsonb_typeof(p_round3) = 'object'
     and p_round3 <> '{}'::jsonb then
    insert into public.application_rounds (
      application_id,
      round_number,
      round_type,
      round_status,
      pass_mark,
      details
    )
    values (
      p_application_id,
      3,
      coalesce(p_round3 ->> 'round_type', 'HR Interview'),
      coalesce(p_round3 ->> 'round_status', 'Pending'),
      nullif(p_round3 ->> 'pass_mark', '')::numeric,
      coalesce(p_round3 -> 'details', '{}'::jsonb)
    )
    on conflict (application_id, round_number) do update
      set round_type = excluded.round_type,
          round_status = excluded.round_status,
          pass_mark = excluded.pass_mark,
          details = excluded.details;
  end if;

  if p_events is not null and jsonb_typeof(p_events) = 'array' then
    for v_event in
      select elem
        from jsonb_array_elements(p_events) as elem
    loop
      if jsonb_typeof(v_event) = 'object' then
        insert into public.application_events (
          application_id,
          actor_id,
          action,
          from_status,
          to_status,
          metadata
        )
        values (
          p_application_id,
          nullif(v_event ->> 'actor_id', '')::uuid,
          v_event ->> 'action',
          v_event ->> 'from_status',
          v_event ->> 'to_status',
          coalesce(v_event -> 'metadata', '{}'::jsonb)
        );
      end if;
    end loop;
  end if;

  return jsonb_build_object('ok', true);
end;
$$;

revoke all on function public.round2_submit_atomic(uuid, jsonb, jsonb, jsonb, jsonb) from public;
revoke all on function public.round2_submit_atomic(uuid, jsonb, jsonb, jsonb, jsonb) from anon, authenticated;
grant execute on function public.round2_submit_atomic(uuid, jsonb, jsonb, jsonb, jsonb) to service_role;

-- ---------------------------------------------------------------------------
-- 2. Atomic application deletion. Child tables are deleted in FK-safe order
--    inside the same transaction; hr_attempts cascades to answers/events/media.
--    Storage objects are removed by the backend only after this commits.
-- ---------------------------------------------------------------------------
create or replace function public.delete_application_atomic(
  p_application_id uuid
)
returns jsonb
language plpgsql
security invoker
set search_path = public
as $$
declare
  v_exists boolean;
begin
  select true
    into v_exists
    from public.applications
   where id = p_application_id
   for update;

  if not coalesce(v_exists, false) then
    return jsonb_build_object('deleted', false);
  end if;

  delete from public.application_events
   where application_id = p_application_id;
  delete from public.recruiter_notes
   where application_id = p_application_id;
  delete from public.resume_analyses
   where application_id = p_application_id;
  delete from public.resumes
   where application_id = p_application_id;
  delete from public.application_rounds
   where application_id = p_application_id;
  delete from public.hr_attempts
   where application_id = p_application_id;
  delete from public.applications
   where id = p_application_id;

  return jsonb_build_object('deleted', true);
end;
$$;

revoke all on function public.delete_application_atomic(uuid) from public;
revoke all on function public.delete_application_atomic(uuid) from anon, authenticated;
grant execute on function public.delete_application_atomic(uuid) to service_role;

notify pgrst, 'reload schema';

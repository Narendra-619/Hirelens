-- 009_round3_phase2_hardening.sql
-- Phase 2: atomic answer merge, insert-only backfill, and evidence-gap marker.
-- Apply manually in the Supabase SQL Editor. This file never deletes an answer
-- row and never overwrites an existing hr_answers row.

-- ---------------------------------------------------------------------------
-- 1. Verify the unique constraint required by the hr_answers upsert.
--    The backend uses on_conflict="attempt_id,question_id".
-- ---------------------------------------------------------------------------
select conname, pg_get_constraintdef(c.oid) as definition
from pg_constraint c
join pg_class t on t.oid = c.conrelid
join pg_namespace n on n.oid = t.relnamespace
where n.nspname = 'public'
  and t.relname = 'hr_answers'
  and c.contype = 'u';

-- Preflight: must return 0 rows. If it returns rows, stop and escalate.
-- Do not delete rows to make the constraint pass.
select attempt_id, question_id, count(*) as duplicate_rows
from public.hr_answers
group by attempt_id, question_id
having count(*) > 1;

-- Add the constraint only when an equivalent one is absent.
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
-- 2. Atomic merge of one answer into application_rounds.details.answers.
--    The backend calls this as rpc("round3_merge_answer", {...}).
--    The row lock serializes concurrent answer writes for the same round.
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
grant execute on function public.round3_merge_answer(uuid, text, jsonb) to service_role;

-- Make the new RPC visible to PostgREST without waiting for a dashboard restart.
notify pgrst, 'reload schema';

-- ---------------------------------------------------------------------------
-- 3. Insert-only repair for the affected attempt.
--    Only missing (attempt_id, question_id) pairs are inserted. Existing rows
--    are never updated. Replace the attempt UUID only when repairing another
--    attempt.
-- ---------------------------------------------------------------------------
insert into public.hr_answers (
  attempt_id,
  question_id,
  audio_storage_path,
  audio_duration_sec,
  transcript,
  scores,
  delivery_metrics,
  ai_reasoning,
  submitted_at
)
select
  a.id,
  q.key,
  nullif(q.value ->> 'audio_storage_path', ''),
  case
    when coalesce(q.value ->> 'audio_duration_sec', '') ~ '^[0-9]+(\.[0-9]+)?$'
      then (q.value ->> 'audio_duration_sec')::numeric(6, 2)
    else null
  end,
  coalesce(q.value ->> 'transcript', ''),
  case
    when jsonb_typeof(q.value -> 'scores') = 'object' then q.value -> 'scores'
    else '{}'::jsonb
  end,
  case
    when jsonb_typeof(q.value -> 'delivery_metrics') = 'object'
      then q.value -> 'delivery_metrics'
    else '{}'::jsonb
  end,
  coalesce(q.value ->> 'ai_reasoning', ''),
  case
    when coalesce(q.value ->> 'submitted_at', '') ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}'
      then (q.value ->> 'submitted_at')::timestamptz
    else null
  end
from public.hr_attempts a
join public.application_rounds r
  on r.application_id = a.application_id
 and r.round_number = 3
cross join lateral jsonb_each(
  coalesce(r.details -> 'answers', '{}'::jsonb)
) as q(key, value)
where a.id = 'c806fa73-4c69-4452-a6d1-00e11e98c833'::uuid
  and jsonb_typeof(q.value) = 'object'
  and (
    nullif(q.value ->> 'audio_storage_path', '') is not null
    or coalesce(q.value ->> 'transcript', '') <> ''
  )
  and not exists (
    select 1
    from public.hr_answers h
    where h.attempt_id = a.id
      and h.question_id = q.key
  )
on conflict (attempt_id, question_id) do nothing;

-- Verification: q1_4 should now be present and the other rows untouched.
select
  h.question_id,
  (h.transcript is not null and h.transcript <> '') as has_transcript,
  (h.audio_storage_path is not null) as has_audio
from public.hr_answers h
join public.hr_attempts a on a.id = h.attempt_id
where a.application_id = '89651de1-4d75-4d78-bab5-dc45b97270ba'::uuid
order by h.question_id;

-- ---------------------------------------------------------------------------
-- 4. Mark the affected attempt's proctoring evidence as possibly incomplete.
--    Existing details keys are preserved. The update is skipped when the flag
--    is already true, so it is idempotent and never rewrites an existing gap.
-- ---------------------------------------------------------------------------
update public.application_rounds
set details =
  jsonb_set(
    coalesce(details, '{}'::jsonb),
    '{proctoring_evidence_incomplete}',
    'true'::jsonb,
    true
  )
  || jsonb_build_object(
       'proctoring_evidence_gap',
       coalesce(details -> 'proctoring_evidence_gap', '{}'::jsonb)
         || jsonb_build_object(
              'attempt_id', 'c806fa73-4c69-4452-a6d1-00e11e98c833',
              'reason', 'Attempt lookup failed at 2026-12-04T18:12:00Z; telemetry after 2026-12-04T18:11:51Z may be missing.',
              'detected_at', now()::text
            )
     )
where application_id = '89651de1-4d75-4d78-bab5-dc45b97270ba'::uuid
  and round_number = 3
  and not (
    coalesce(details, '{}'::jsonb)
      @> '{"proctoring_evidence_incomplete": true}'::jsonb
  );

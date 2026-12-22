-- round3_phase2_data_repair.sql
-- One-off manual repair extracted from the historical
-- 009_round3_phase2_hardening.sql migration. This file is intentionally outside
-- backend/sql so automated schema application does not run it. It never
-- deletes rows and never overwrites existing hr_answers rows. Review the target
-- identifiers and run manually in the Supabase SQL Editor only for the
-- affected deployment. Replace the attempt/application ids only when repairing
-- another incident.

-- ---------------------------------------------------------------------------
-- 1. Insert-only repair for the affected attempt.
--    Only missing (attempt_id, question_id) pairs are inserted. Existing rows
--    are never updated.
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
-- 2. Mark the affected attempt's proctoring evidence as possibly incomplete.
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

-- 008_round3_attempt_uniqueness.sql
-- Guarantees at most one active Round 3 attempt per application.
-- Do not delete history or edit statuses to make this pass.

-- Preflight: must return 0 rows. If it returns rows, stop and escalate.
select application_id, count(*) as active_attempts
from public.hr_attempts
where status = 'in_progress'
group by application_id
having count(*) > 1;

-- Atomic guarantee for concurrent /start calls. The backend still catches
-- 23505 and returns the winning in_progress row, because two requests can
-- both pass the initial lookup before either insert commits.
create unique index if not exists uq_hr_attempts_one_in_progress
    on public.hr_attempts (application_id)
    where status = 'in_progress';

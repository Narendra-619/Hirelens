-- Migration 019: Candidate per-role re-apply cooldown ledger
-- Prevents delete-and-reapply or withdraw-and-reapply loops against the same
-- job_role_id by recording a cooldown window (default 90 days) whenever a
-- candidate withdraws or deletes an application. Admin deletions bypass and
-- clear cooldowns so true resets remain possible.
--
-- Rollback:
--   DROP TABLE IF EXISTS public.application_cooldowns;

CREATE TABLE IF NOT EXISTS public.application_cooldowns (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    candidate_id uuid NOT NULL REFERENCES public.profiles(id) ON DELETE CASCADE,
    job_role_id uuid NOT NULL REFERENCES public.job_roles(id) ON DELETE CASCADE,
    reason text NOT NULL CHECK (reason IN ('deleted', 'withdrawn', 'rejected')),
    cooldown_until timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_application_cooldowns_lookup
    ON public.application_cooldowns (candidate_id, job_role_id, cooldown_until DESC);

ALTER TABLE public.application_cooldowns ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.application_cooldowns FROM public;
REVOKE ALL ON TABLE public.application_cooldowns FROM anon, authenticated;

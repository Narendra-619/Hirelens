-- Migration 018: Fix column reference in round3_list_pending_refs (R3-05)
--
-- Migration 017 ordered by ar.updated_at, which does not exist on
-- public.application_rounds (it has started_at, completed_at, and created_at).
-- Because of that, every live call to round3_list_pending_refs failed with
-- SQLSTATE 42703 ("column ar.updated_at does not exist") and fell back to the
-- full-table scan.
--
-- This migration replaces the function to order by COALESCE(ar.started_at, ar.created_at).
--
-- Rollback:
--   Re-apply backend/sql/017_round3_pending_queue_rpc.sql (or DROP FUNCTION
--   IF EXISTS public.round3_list_pending_refs(integer, integer, integer);).

CREATE OR REPLACE FUNCTION public.round3_list_pending_refs(
  p_lease_seconds integer DEFAULT 90,
  p_max_attempts integer DEFAULT 4,
  p_limit integer DEFAULT 10
)
RETURNS TABLE (
  application_id uuid,
  question_id text
)
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = public
AS $$
DECLARE
  v_now timestamptz := now();
  v_lease_cutoff timestamptz := v_now - make_interval(secs => GREATEST(1, COALESCE(p_lease_seconds, 90)));
  v_max_attempts integer := GREATEST(1, COALESCE(p_max_attempts, 4));
  v_limit integer := GREATEST(1, COALESCE(p_limit, 10));
  v_row public.application_rounds%ROWTYPE;
  v_qid text;
  v_ans jsonb;
  v_status text;
  v_attempts integer;
  v_claimed_at timestamptz;
  v_retry_after timestamptz;
  v_returned integer := 0;
BEGIN
  FOR v_row IN
    SELECT *
    FROM public.application_rounds ar
    WHERE ar.round_number = 3
      AND (ar.details -> 'answers') @? '$.* ? (@.evaluation_status == "received" || @.evaluation_status == "processing")'
    ORDER BY COALESCE(ar.started_at, ar.created_at) ASC NULLS LAST
    LIMIT v_limit * 3
    FOR UPDATE OF ar SKIP LOCKED
  LOOP
    IF v_row.details IS NULL OR jsonb_typeof(v_row.details -> 'answers') <> 'object' THEN
      CONTINUE;
    END IF;

    FOR v_qid, v_ans IN
      SELECT key, value
      FROM jsonb_each(v_row.details -> 'answers')
    LOOP
      IF jsonb_typeof(v_ans) <> 'object' THEN
        CONTINUE;
      END IF;
      v_status := lower(trim(COALESCE(v_ans ->> 'evaluation_status', '')));
      IF v_status NOT IN ('received', 'processing') THEN
        CONTINUE;
      END IF;

      BEGIN
        v_attempts := COALESCE(NULLIF(v_ans ->> 'evaluation_attempts', '')::integer, 0);
      EXCEPTION WHEN OTHERS THEN
        v_attempts := 0;
      END;

      IF v_status = 'processing' THEN
        BEGIN
          v_claimed_at := NULLIF(v_ans ->> 'evaluation_claimed_at', '')::timestamptz;
        EXCEPTION WHEN OTHERS THEN
          v_claimed_at := NULL;
        END;
        IF v_claimed_at IS NOT NULL AND v_claimed_at > v_lease_cutoff THEN
          CONTINUE;
        END IF;
      ELSE
        BEGIN
          v_retry_after := NULLIF(v_ans ->> 'evaluation_retry_after', '')::timestamptz;
        EXCEPTION WHEN OTHERS THEN
          v_retry_after := NULL;
        END;
        IF v_retry_after IS NOT NULL AND v_retry_after > v_now THEN
          CONTINUE;
        END IF;
      END IF;

      IF v_attempts >= v_max_attempts AND v_status <> 'processing' THEN
        -- Exhausted rows are finalized by process_candidate once
      END IF;

      application_id := v_row.application_id;
      question_id := v_qid;
      RETURN NEXT;
      v_returned := v_returned + 1;
      IF v_returned >= v_limit THEN
        RETURN;
      END IF;
    END LOOP;
  END LOOP;
END;
$$;

REVOKE ALL ON FUNCTION public.round3_list_pending_refs(integer, integer, integer) FROM public;
REVOKE ALL ON FUNCTION public.round3_list_pending_refs(integer, integer, integer) FROM anon, authenticated;

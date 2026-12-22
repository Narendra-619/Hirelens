-- Migration 016: Atomic Round 2 completion & package guards (R2-03)
-- Prevents concurrent double-submissions and stale pre-reconduct submissions
-- from overwriting a finalized or newly reset Round 2 attempt across workers.
-- Preserves the return type (jsonb) and privilege revocations from 013.
--
-- Rollback:
--   Re-run backend/sql/013_atomic_round2_and_delete.sql to restore the prior
--   round2_submit_atomic definition if needed.

CREATE OR REPLACE FUNCTION public.round2_submit_atomic(
  p_application_id uuid,
  p_round2 jsonb,
  p_application_patch jsonb DEFAULT '{}'::jsonb,
  p_round3 jsonb DEFAULT NULL,
  p_events jsonb DEFAULT '[]'::jsonb
)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = public
AS $$
DECLARE
  v_round2 jsonb := COALESCE(p_round2, '{}'::jsonb);
  v_app_patch jsonb := COALESCE(p_application_patch, '{}'::jsonb);
  v_event jsonb;
  v_existing public.application_rounds%ROWTYPE;
  v_current_pkg text;
  v_expected_pkg text;
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM public.applications
    WHERE id = p_application_id
    FOR UPDATE
  ) THEN
    RAISE EXCEPTION 'Application % not found', p_application_id USING ERRCODE = 'P0002';
  END IF;

  SELECT *
  INTO v_existing
  FROM public.application_rounds
  WHERE application_id = p_application_id
    AND round_number = 2
  FOR UPDATE;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'Round 2 row not found for application %', p_application_id USING ERRCODE = 'P0002';
  END IF;

  IF v_existing.completed_at IS NOT NULL
     OR v_existing.score IS NOT NULL
     OR v_existing.round_status IN ('Passed', 'Failed', 'Under Review') THEN
    RAISE EXCEPTION 'Round 2 has already been finalized for application %', p_application_id USING ERRCODE = 'P0002';
  END IF;

  IF v_existing.started_at IS NULL
     AND NULLIF(COALESCE(v_existing.details->>'assessment_started_at', ''), '') IS NULL THEN
    RAISE EXCEPTION 'Round 2 attempt is no longer active for application %', p_application_id USING ERRCODE = 'P0002';
  END IF;

  v_current_pkg := NULLIF(COALESCE(v_existing.details->>'package_id', ''), '');
  v_expected_pkg := NULLIF(
    COALESCE(
      v_round2->'details'->>'scored_package_id',
      v_round2->'details'->>'package_id',
      ''
    ),
    ''
  );
  IF v_current_pkg IS NOT NULL
     AND v_expected_pkg IS NOT NULL
     AND v_current_pkg IS DISTINCT FROM v_expected_pkg THEN
    RAISE EXCEPTION 'Stale Round 2 package after reconduct for application %', p_application_id USING ERRCODE = 'P0002';
  END IF;

  INSERT INTO public.application_rounds (
    application_id,
    round_number,
    round_type,
    round_status,
    score,
    pass_mark,
    completed_at,
    details
  )
  VALUES (
    p_application_id,
    2,
    COALESCE(NULLIF(v_round2->>'round_type', ''), 'Technical Quiz'),
    COALESCE(NULLIF(v_round2->>'round_status', ''), 'In Progress'),
    NULLIF(v_round2->>'score', '')::numeric,
    COALESCE(NULLIF(v_round2->>'pass_mark', '')::numeric, 80),
    COALESCE(NULLIF(v_round2->>'completed_at', '')::timestamptz, now()),
    COALESCE(v_round2->'details', '{}'::jsonb)
  )
  ON CONFLICT (application_id, round_number) DO UPDATE
  SET
    round_type = EXCLUDED.round_type,
    round_status = EXCLUDED.round_status,
    score = EXCLUDED.score,
    pass_mark = EXCLUDED.pass_mark,
    completed_at = EXCLUDED.completed_at,
    details = EXCLUDED.details;

  IF v_app_patch <> '{}'::jsonb THEN
    UPDATE public.applications
    SET
      decision_status = COALESCE(NULLIF(v_app_patch->>'decision_status', ''), decision_status),
      current_stage = COALESCE(NULLIF(v_app_patch->>'current_stage', ''), current_stage),
      current_round_number = COALESCE(
        NULLIF(v_app_patch->>'current_round_number', '')::integer,
        current_round_number
      ),
      updated_at = COALESCE(
        NULLIF(v_app_patch->>'updated_at', '')::timestamptz,
        updated_at
      )
    WHERE id = p_application_id;
  END IF;

  IF p_round3 IS NOT NULL
     AND jsonb_typeof(p_round3) = 'object'
     AND p_round3 <> '{}'::jsonb THEN
    INSERT INTO public.application_rounds (
      application_id,
      round_number,
      round_type,
      round_status,
      pass_mark,
      details
    )
    VALUES (
      p_application_id,
      3,
      COALESCE(NULLIF(p_round3->>'round_type', ''), 'HR Interview'),
      COALESCE(NULLIF(p_round3->>'round_status', ''), 'Pending'),
      COALESCE(NULLIF(p_round3->>'pass_mark', '')::numeric, 65),
      COALESCE(p_round3->'details', '{}'::jsonb)
    )
    ON CONFLICT (application_id, round_number) DO UPDATE
    SET
      round_type = EXCLUDED.round_type,
      round_status = EXCLUDED.round_status,
      pass_mark = EXCLUDED.pass_mark,
      details = EXCLUDED.details;
  END IF;

  IF p_events IS NOT NULL AND jsonb_typeof(p_events) = 'array' THEN
    FOR v_event IN
      SELECT elem
      FROM jsonb_array_elements(p_events) AS elem
    LOOP
      IF jsonb_typeof(v_event) = 'object' THEN
        INSERT INTO public.application_events (
          application_id,
          actor_id,
          action,
          from_status,
          to_status,
          metadata
        )
        VALUES (
          p_application_id,
          NULLIF(v_event->>'actor_id', '')::uuid,
          COALESCE(NULLIF(v_event->>'action', ''), 'round_2_event'),
          NULLIF(v_event->>'from_status', ''),
          NULLIF(v_event->>'to_status', ''),
          COALESCE(v_event->'metadata', '{}'::jsonb)
        );
      END IF;
    END LOOP;
  END IF;

  RETURN jsonb_build_object('ok', true);
END;
$$;

REVOKE ALL ON FUNCTION public.round2_submit_atomic(uuid, jsonb, jsonb, jsonb, jsonb) FROM public;
REVOKE ALL ON FUNCTION public.round2_submit_atomic(uuid, jsonb, jsonb, jsonb, jsonb) FROM anon, authenticated;

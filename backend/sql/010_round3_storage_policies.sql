-- 010_round3_storage_policies.sql
-- Migration 010: Restrict interview media buckets to the backend service role.
--
-- Resume, audio and snapshot objects are written and signed only by the
-- FastAPI backend using the service-role key. The service role bypasses RLS,
-- so restrictive deny policies for client roles lock these buckets down even
-- if a broad permissive policy exists in the dashboard or another migration.

drop policy if exists "interview_media_service_role_only" on storage.objects;

create policy "interview_media_service_role_only"
    on storage.objects
    as restrictive
    for all
    to anon, authenticated
    using (bucket_id not in ('resumes', 'hr-audio', 'hr-snapshots'))
    with check (bucket_id not in ('resumes', 'hr-audio', 'hr-snapshots'));

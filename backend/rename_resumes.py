"""Rename stored resumes to candidate-name + timestamp filenames.

Run from the project root:

    python -m backend.rename_resumes
    python -m backend.rename_resumes --apply

The default mode is a dry run. Existing scores, statuses, and passwords are
left unchanged.
"""

import argparse
from datetime import datetime, timezone
from pathlib import Path

from backend.core.config import get_settings
from backend.core.logging import configure_logging, get_logger
from backend.db.client import get_supabase
from backend.services.storage import build_resume_storage_path

logger = get_logger(__name__)


def _parse_uploaded_at(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _candidate_name(profile: dict) -> str:
    return profile.get("full_name") or (profile.get("email") or "").split("@")[0]


def _load_rows(client) -> list[tuple[dict, str | None]]:
    rows = (
        client.table("resumes")
        .select("id,storage_path,original_filename,uploaded_at,application_id")
        .execute()
        .data
        or []
    )
    if not rows:
        return []

    application_ids = list({row["application_id"] for row in rows})
    applications = (
        client.table("applications")
        .select("id,candidate_id")
        .in_("id", application_ids)
        .execute()
        .data
        or []
    )
    candidate_by_application = {
        application["id"]: application.get("candidate_id")
        for application in applications
    }

    candidate_ids = list(
        {candidate_id for candidate_id in candidate_by_application.values() if candidate_id}
    )
    profiles = (
        client.table("profiles")
        .select("id,full_name,email")
        .in_("id", candidate_ids)
        .execute()
        .data
        or []
    )
    profile_by_id = {profile["id"]: profile for profile in profiles}

    planned = []
    for row in rows:
        candidate_id = candidate_by_application.get(row["application_id"])
        if not candidate_id:
            logger.error(
                "No candidate found for application %s; skipping resume %s",
                row["application_id"],
                row["id"],
            )
            planned.append((row, None))
            continue

        filename = row.get("original_filename") or Path(row["storage_path"]).name
        if not Path(filename).suffix:
            filename = Path(row["storage_path"]).name
        try:
            uploaded_at = _parse_uploaded_at(row["uploaded_at"])
        except (TypeError, ValueError):
            logger.warning(
                "Invalid uploaded_at for resume %s; using the current time",
                row["id"],
            )
            uploaded_at = datetime.now(timezone.utc)

        new_path = build_resume_storage_path(
            candidate_id,
            row["application_id"],
            _candidate_name(profile_by_id.get(candidate_id, {})),
            filename,
            uploaded_at,
        )
        planned.append((row, new_path))
    return planned


def _rename_row(client, bucket, row: dict, new_path: str) -> str:
    old_path = row["storage_path"]
    if old_path == new_path:
        return "skipped"

    if bucket.exists(new_path):
        if bucket.exists(old_path):
            raise RuntimeError(f"Destination already exists: {new_path}")
        client.table("resumes").update({"storage_path": new_path}).eq(
            "id", row["id"]
        ).execute()
        return "repaired"

    if not bucket.exists(old_path):
        logger.warning(
            "Storage object is missing; leaving resumes.storage_path unchanged: %s",
            old_path,
        )
        return "missing"

    bucket.move(old_path, new_path)
    try:
        client.table("resumes").update({"storage_path": new_path}).eq(
            "id", row["id"]
        ).execute()
    except Exception:
        try:
            bucket.move(new_path, old_path)
        except Exception:
            logger.exception(
                "Could not roll back storage move for resume %s from %s to %s",
                row["id"],
                new_path,
                old_path,
            )
        raise
    return "renamed"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Rename stored resume objects to candidate-name + timestamp filenames."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Move storage objects and update resumes.storage_path. Default is dry run.",
    )
    args = parser.parse_args()

    configure_logging()
    client = get_supabase()
    bucket = client.storage.from_(get_settings().resume_bucket)
    planned = _load_rows(client)
    if not planned:
        print("No resumes found.")
        return 0

    print(f"{'Applying' if args.apply else 'Dry run'}: {len(planned)} resume(s)")
    renamed = 0
    skipped = 0
    repaired = 0
    missing = 0
    failed = 0

    for row, new_path in planned:
        if not new_path:
            failed += 1
            continue
        print(f"{row['storage_path']}\n  -> {new_path}")
        if not args.apply:
            continue
        try:
            outcome = _rename_row(client, bucket, row, new_path)
        except Exception:
            logger.exception("Could not rename resume %s", row["id"])
            failed += 1
            continue
        if outcome == "renamed":
            renamed += 1
        elif outcome == "repaired":
            repaired += 1
        elif outcome == "missing":
            missing += 1
        else:
            skipped += 1

    if args.apply:
        print(
            f"Renamed: {renamed}; repaired: {repaired}; "
            f"skipped: {skipped}; missing: {missing}; failed: {failed}"
        )
    return 1 if failed or missing else 0


if __name__ == "__main__":
    raise SystemExit(main())

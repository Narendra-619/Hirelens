"""90-day Round 3 biometric and interview media retention purge (dry-run by default).

Usage:
    python -m backend.scripts.purge_expired_media              # dry run (default)
    python -m backend.scripts.purge_expired_media --days 90    # dry run with explicit TTL
    python -m backend.scripts.purge_expired_media --apply      # actually delete expired media
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Set

from backend.db.client import get_supabase
from backend.services.storage import (
    delete_media_file,
    purge_candidate_biometric_snapshots,
)

logger = logging.getLogger(__name__)
DEFAULT_RETENTION_DAYS = 90
_PAGE_SIZE = 500


def _parse_iso(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _fetch_all_rows(query_builder) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    offset = 0
    while True:
        try:
            page = query_builder.range(offset, offset + _PAGE_SIZE - 1).execute().data or []
        except AttributeError:
            rows.extend(query_builder.execute().data or [])
            break
        if not page:
            break
        rows.extend(page)
        if len(page) < _PAGE_SIZE:
            break
        offset += len(page)
    return rows


def run_purge(*, days: int = DEFAULT_RETENTION_DAYS, apply: bool = False) -> Dict[str, Any]:
    """Finds (and only if ``apply=True``, purges) Round 3 media older than ``days``."""
    retention_days = max(1, int(days))
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    supabase = get_supabase()

    attempts_by_app: Dict[str, Set[str]] = {}
    audio_paths: Set[str] = set()
    expired_apps: Set[str] = set()
    errors: List[str] = []

    try:
        attempt_rows = _fetch_all_rows(
            supabase.table("hr_attempts")
            .select("id, application_id, completed_at, updated_at")
            .lt("completed_at", cutoff.isoformat())
        )
    except Exception as exc:
        msg = f"hr_attempts query failed: {exc}"
        logger.warning("Could not query hr_attempts for retention purge: %s", exc)
        errors.append(msg)
        attempt_rows = []

    for row in attempt_rows:
        app_id = str(row.get("application_id") or "").strip()
        att_id = str(row.get("id") or "").strip()
        ts = _parse_iso(row.get("completed_at") or row.get("updated_at"))
        if not app_id or ts is None or ts >= cutoff:
            continue
        expired_apps.add(app_id)
        if att_id:
            attempts_by_app.setdefault(app_id, set()).add(att_id)

    try:
        round_rows = _fetch_all_rows(
            supabase.table("application_rounds")
            .select("application_id, completed_at, details")
            .lt("completed_at", cutoff.isoformat())
        )
    except Exception as exc:
        msg = f"application_rounds query failed: {exc}"
        logger.warning("Could not query application_rounds for retention purge: %s", exc)
        errors.append(msg)
        round_rows = []

    for row in round_rows:
        app_id = str(row.get("application_id") or "").strip()
        ts = _parse_iso(row.get("completed_at"))
        if not app_id or ts is None or ts >= cutoff:
            continue
        expired_apps.add(app_id)
        details = row.get("details") if isinstance(row.get("details"), dict) else {}
        answers = details.get("answers") if isinstance(details.get("answers"), dict) else {}
        for ans in answers.values():
            if isinstance(ans, dict):
                path = str(ans.get("audio_storage_path") or "").strip()
                if path:
                    audio_paths.add(path)

    deleted_snapshots = 0
    deleted_audio = 0
    if apply:
        for app_id in sorted(expired_apps):
            deleted_snapshots += purge_candidate_biometric_snapshots(
                app_id, attempt_ids=sorted(attempts_by_app.get(app_id) or ())
            )
        for path in sorted(audio_paths):
            if delete_media_file(path):
                deleted_audio += 1

    return {
        "dry_run": not apply,
        "retention_days": retention_days,
        "cutoff_utc": cutoff.isoformat(),
        "expired_applications": len(expired_apps),
        "application_ids": sorted(expired_apps),
        "attempt_ids": sorted(
            {att_id for ids in attempts_by_app.values() for att_id in ids}
        ),
        "audio_paths_count": len(audio_paths),
        "audio_paths": sorted(audio_paths),
        "deleted_snapshots": deleted_snapshots,
        "deleted_audio": deleted_audio,
        "errors": errors,
    }


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Purge Round 3 biometric snapshots and audio older than the retention window."
    )
    parser.add_argument(
        "--days",
        type=int,
        default=DEFAULT_RETENTION_DAYS,
        help="Retention period in days (default: 90).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Delete expired media. Without this flag, runs in dry-run mode only.",
    )
    args = parser.parse_args(argv)
    summary = run_purge(days=args.days, apply=args.apply)
    print(json.dumps(summary, indent=2))
    return 1 if summary.get("errors") else 0


if __name__ == "__main__":
    raise SystemExit(main())

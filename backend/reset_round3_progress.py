"""Reset all Round 3 (HR Interview) progress for an application.

Intended for cases where a candidate hit the reconduct limit or needs a clean
Round 3 slate (bypassing ``reconduct_application_round``'s max_reconducts check).
Runs in dry-run mode by default; pass ``--apply`` to commit changes.

Usage (from the repository root):
    python -m backend.reset_round3_progress
    python -m backend.reset_round3_progress --application-id <UUID> --apply
    python -m backend.reset_round3_progress --application-id <UUID> --apply --keep-media
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional, Set

from backend.db.client import get_supabase
from backend.services.storage import delete_media_file

DEFAULT_APPLICATION_ID = "89651de1-4d75-4d78-bab5-dc45b97270ba"

ROUND3_RESET_DETAIL_KEYS = (
    "attempt_id",
    "answers",
    "proctoring",
    "proctoring_events",
    "proctoring_risk_score",
    "proctoring_severity",
    "proctoring_evidence_incomplete",
    "proctoring_evidence_gap",
    "overall_score",
    "score",
    "round_status",
    "evaluation_status",
    "evaluated_at",
    "evaluating",
    "queued_at",
    "ai_recommendation",
    "ai_summary",
    "review_status",
    "review_required",
    "review_reasons",
    "needs_human_review",
    "pending_evaluation_questions",
    "no_speech_questions",
    "final_decision",
    "finalized_by",
    "finalized_at",
    "decision_reason",
    "recruiter_override_reason",
    "precheck_data",
    "consent_at",
    "consent_version",
    "started_at",
    "completed_at",
    "served_questions",
    "served_questions_saved_at",
    "previous_attempts",
    "excluded_question_ids",
    "reconduct_count",
    "reconducted_at",
    "reconducted_by",
    "reconduct_reason",
    "issue_pending",
    "latest_issue_report",
)


def _collect_media_paths(
    details: Dict[str, Any],
    hr_answer_rows: List[Dict[str, Any]],
    media_rows: List[Dict[str, Any]],
) -> List[str]:
    paths: Set[str] = set()

    for row in hr_answer_rows:
        p = str(row.get("audio_storage_path") or "").strip()
        if p:
            paths.add(p)

    for row in media_rows:
        p = str(row.get("storage_path") or "").strip()
        if p:
            paths.add(p)

    def _from_answers(answers_obj: Any) -> None:
        if not isinstance(answers_obj, dict):
            return
        for ans in answers_obj.values():
            if isinstance(ans, dict):
                p = str(ans.get("audio_storage_path") or "").strip()
                if p:
                    paths.add(p)

    _from_answers(details.get("answers"))
    for prev in details.get("previous_attempts") or []:
        if isinstance(prev, dict):
            _from_answers(prev.get("answers"))

    return sorted(paths)


def _delete_local_or_remote_media(path: str) -> bool:
    if path.startswith(("practice/", "emergency/")):
        return False
    if path.startswith("local:"):
        rel = path.replace("local:", "").lstrip("/\\")
        base_dir = Path("backend/storage/audio").resolve()
        target = (base_dir / rel).resolve()
        if target != base_dir and base_dir in target.parents and target.is_file():
            target.unlink(missing_ok=True)
            return True
        return False
    if path.startswith("emergency:"):
        return False
    return delete_media_file(path)


def _purge_snapshot_prefixes(
    supabase: Any,
    application_id: str,
    attempt_ids: List[str],
    bucket: str = "hr-snapshots",
) -> int:
    prefixes = {f"{application_id}/snapshots"}
    for att_id in attempt_ids:
        prefixes.add(f"{att_id}/snapshots")

    removed = 0
    for prefix in sorted(prefixes):
        try:
            items = supabase.storage.from_(bucket).list(prefix, {"limit": 1000}) or []
            targets = []
            for item in items:
                name = item.get("name") if isinstance(item, dict) else getattr(item, "name", None)
                if name:
                    targets.append(f"{prefix}/{name}")
            if targets:
                supabase.storage.from_(bucket).remove(targets)
                removed += len(targets)
        except Exception:
            continue
    return removed


def reset_round3_progress(
    application_id: str,
    *,
    apply: bool = False,
    delete_media: bool = True,
    reason: str = "Manual Round 3 reset after crossing reconduct limit",
    supabase: Any = None,
) -> Dict[str, Any]:
    """Inspects and (when ``apply=True``) removes all Round 3 progress."""
    client = supabase or get_supabase()

    app_rows = (
        client.table("applications")
        .select("id, candidate_id, current_stage, current_round_number, decision_status")
        .eq("id", application_id)
        .limit(1)
        .execute()
        .data
        or []
    )
    if not app_rows:
        raise RuntimeError(f"Application not found: {application_id}")
    app = app_rows[0]

    r3_rows = (
        client.table("application_rounds")
        .select("*")
        .eq("application_id", application_id)
        .eq("round_number", 3)
        .limit(1)
        .execute()
        .data
        or []
    )
    round3_row = r3_rows[0] if r3_rows else None
    details = dict((round3_row or {}).get("details") or {})

    attempts = (
        client.table("hr_attempts")
        .select("id, status, started_at, completed_at, overall_score")
        .eq("application_id", application_id)
        .order("created_at", desc=False)
        .execute()
        .data
        or []
    )
    attempt_ids = [str(row["id"]) for row in attempts if row.get("id")]

    hr_answer_rows: List[Dict[str, Any]] = []
    proctor_event_rows: List[Dict[str, Any]] = []
    media_rows: List[Dict[str, Any]] = []
    for att_id in attempt_ids:
        hr_answer_rows.extend(
            client.table("hr_answers")
            .select("id, attempt_id, question_id, audio_storage_path")
            .eq("attempt_id", att_id)
            .execute()
            .data
            or []
        )
        proctor_event_rows.extend(
            client.table("proctor_events")
            .select("id, attempt_id")
            .eq("attempt_id", att_id)
            .execute()
            .data
            or []
        )
        media_rows.extend(
            client.table("media")
            .select("id, attempt_id, storage_path")
            .eq("attempt_id", att_id)
            .execute()
            .data
            or []
        )

    media_paths = _collect_media_paths(details, hr_answer_rows, media_rows)
    summary: Dict[str, Any] = {
        "application_id": application_id,
        "candidate_id": app.get("candidate_id"),
        "current_stage": app.get("current_stage"),
        "decision_status": app.get("decision_status"),
        "round3_status": (round3_row or {}).get("round_status"),
        "round3_score": (round3_row or {}).get("score"),
        "reconduct_count": details.get("reconduct_count", 0),
        "previous_attempts_count": len(details.get("previous_attempts") or []),
        "details_answer_keys": sorted((details.get("answers") or {}).keys())
        if isinstance(details.get("answers"), dict)
        else [],
        "hr_attempts_count": len(attempt_ids),
        "attempt_ids": attempt_ids,
        "hr_answers_count": len(hr_answer_rows),
        "proctor_events_count": len(proctor_event_rows),
        "media_rows_count": len(media_rows),
        "media_paths_count": len(media_paths),
        "applied": False,
        "deleted_media_files": 0,
        "deleted_snapshot_files": 0,
    }

    if not apply:
        return summary

    # 1. Remove per-attempt child rows and hr_attempts themselves.
    for att_id in attempt_ids:
        client.table("hr_answers").delete().eq("attempt_id", att_id).execute()
        client.table("proctor_events").delete().eq("attempt_id", att_id).execute()
        client.table("media").delete().eq("attempt_id", att_id).execute()
    if attempt_ids:
        client.table("hr_attempts").delete().eq("application_id", application_id).execute()

    # 2. Reset Round 3 row in application_rounds (including reconduct_count & history).
    cleaned_details = dict(details)
    for key in ROUND3_RESET_DETAIL_KEYS:
        cleaned_details.pop(key, None)

    if round3_row:
        (
            client.table("application_rounds")
            .update(
                {
                    "round_status": "Pending",
                    "score": None,
                    "started_at": None,
                    "completed_at": None,
                    "details": cleaned_details,
                }
            )
            .eq("application_id", application_id)
            .eq("round_number", 3)
            .execute()
        )

    # Clear any downstream Round 4 (Offer) row created after Round 3.
    (
        client.table("application_rounds")
        .delete()
        .eq("application_id", application_id)
        .eq("round_number", 4)
        .execute()
    )

    # 3. Ensure application stage is ready for Round 3.
    now_str = datetime.now(timezone.utc).isoformat()
    (
        client.table("applications")
        .update(
            {
                "current_stage": "Interview",
                "current_round_number": 3,
                "updated_at": now_str,
            }
        )
        .eq("id", application_id)
        .execute()
    )

    # 4. Record audit trail.
    try:
        client.table("application_events").insert(
            {
                "application_id": application_id,
                "action": "round3_progress_reset",
                "metadata": {
                    "round_number": 3,
                    "reason": reason,
                    "removed_attempt_ids": attempt_ids,
                },
            }
        ).execute()
    except Exception:
        pass

    # 5. Optionally remove stored audio/snapshots so no stale files remain.
    if delete_media:
        deleted_media = 0
        for path in media_paths:
            if _delete_local_or_remote_media(path):
                deleted_media += 1
        summary["deleted_media_files"] = deleted_media
        summary["deleted_snapshot_files"] = _purge_snapshot_prefixes(
            client, application_id, attempt_ids
        )

    summary["applied"] = True
    return summary


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Remove all Round 3 (HR Interview) progress for an application."
    )
    parser.add_argument(
        "--application-id",
        default=DEFAULT_APPLICATION_ID,
        help=f"Application UUID (default: {DEFAULT_APPLICATION_ID})",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply changes. Without this flag, runs in dry-run preview mode.",
    )
    parser.add_argument(
        "--keep-media",
        action="store_true",
        help="Keep stored audio and snapshot files in storage.",
    )
    parser.add_argument(
        "--reason",
        default="Manual Round 3 reset after crossing reconduct limit",
        help="Reason recorded in application_events.",
    )
    args = parser.parse_args(argv)

    summary = reset_round3_progress(
        args.application_id,
        apply=args.apply,
        delete_media=not args.keep_media,
        reason=args.reason,
    )

    mode = "APPLIED" if summary["applied"] else "DRY RUN (pass --apply to execute)"
    print(f"[{mode}] Application: {summary['application_id']}")
    print(f"  Stage / Decision     : {summary['current_stage']} / {summary['decision_status']}")
    print(f"  Round 3 Status/Score : {summary['round3_status']} / {summary['round3_score']}")
    print(f"  Reconduct Count      : {summary['reconduct_count']} (archived attempts: {summary['previous_attempts_count']})")
    print(f"  Details Answer Keys  : {summary['details_answer_keys']}")
    print(f"  hr_attempts          : {summary['hr_attempts_count']} {summary['attempt_ids']}")
    print(f"  hr_answers           : {summary['hr_answers_count']}")
    print(f"  proctor_events       : {summary['proctor_events_count']}")
    print(f"  media rows / paths   : {summary['media_rows_count']} / {summary['media_paths_count']}")
    if summary["applied"]:
        print(
            f"  Storage cleaned      : {summary['deleted_media_files']} audio/media file(s), "
            f"{summary['deleted_snapshot_files']} snapshot file(s)"
        )
        print("  Done. Restart the backend (if running) or refresh the candidate page.")
    if summary["decision_status"] in {"Rejected", "Withdrawn"}:
        print(
            f"  WARNING: decision_status is '{summary['decision_status']}'. "
            "Candidate /start will return 403 unless decision_status is updated to Shortlisted."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

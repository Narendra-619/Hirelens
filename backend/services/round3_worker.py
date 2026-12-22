"""Background evaluator for Round 3 AI HR Interview answers.

The ingest endpoint stores each clip and an answer record with
``evaluation_status="received"`` and returns immediately. This worker polls the
durable queue (``application_rounds.details["answers"]`` on round 3), claims
answers with a lease, transcribes/scores them, and finalizes submitted attempts
once every answer is terminal.

Lease fields on each answer record:

* ``evaluation_status``: ``received`` -> ``processing`` -> terminal
* ``evaluation_claimed_at`` / ``evaluation_claimed_by``: lease ownership
* ``evaluation_attempts``: number of evaluation attempts (capped)
* ``evaluation_retry_after``: backoff for transient failures

A record whose ``processing`` lease is older than
``round3_eval_lease_seconds`` is reclaimed by the next sweeper poll. A result
is committed only if the record still belongs to this capture
(``client_answer_id``/``audio_storage_path``/``submitted_at`` unchanged) and
the attempt has not been abandoned or disqualified.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from backend.routers import round3

logger = logging.getLogger("proctoring.worker")

_TERMINAL_ATTEMPT_STATUSES = frozenset(
    {"abandoned", "disqualified", "expired", "cancelled"}
)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def make_worker_id() -> str:
    return f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"


def _answer_identity(record: Dict[str, Any]) -> Tuple[Any, Any, Any]:
    """Identity of one capture. A re-record changes at least one of these."""
    return (
        record.get("client_answer_id"),
        record.get("audio_storage_path"),
        record.get("submitted_at"),
    )


def _is_practice(record: Dict[str, Any], question_id: Optional[str] = None) -> bool:
    return round3._looks_like_practice_question(
        question_id or record.get("question_id"), record
    )


def _duration_sec(record: Dict[str, Any]) -> float:
    return round3._optional_float(record.get("audio_duration_sec")) or 0.0


def _worker_settings_values(settings: Any) -> Tuple[float, int, int]:
    lease = max(
        1.0, float(getattr(settings, "round3_eval_lease_seconds", 180.0) or 180.0)
    )
    max_attempts = max(
        1, int(getattr(settings, "round3_eval_max_attempts", 3) or 3)
    )
    batch = max(1, int(getattr(settings, "round3_worker_batch_size", 10) or 10))
    return lease, max_attempts, batch


def _claim_state(
    record: Dict[str, Any],
    now_dt: datetime,
    lease_seconds: float,
    max_attempts: int,
) -> Optional[str]:
    """Returns ``claim``, ``exhausted`` or ``None`` (not ready/skip)."""
    if not isinstance(record, dict):
        return None
    status = str(record.get("evaluation_status") or "").strip().lower()
    if status not in round3.PENDING_ANSWER_STATUSES:
        return None
    attempts = int(record.get("evaluation_attempts") or 0)
    if status == round3.PROCESSING_ANSWER_STATUS:
        claimed_at = round3._parse_iso_utc(
            record.get("evaluation_claimed_at")
            or record.get("processing_started_at")
        )
        if (
            claimed_at is not None
            and (now_dt - claimed_at).total_seconds() < lease_seconds
        ):
            # Lease is still valid: another worker owns this answer.
            return None
        # A processing record without a timestamp is a legacy crash marker;
        # an expired lease is reclaimed by this sweeper pass.
    else:
        retry_after = round3._parse_iso_utc(record.get("evaluation_retry_after"))
        if retry_after is not None and retry_after > now_dt:
            return None
    if attempts >= max_attempts:
        return "exhausted"
    return "claim"


def _fetch_round3_rows(
    supabase: Any, *, page_size: int = 500, max_rows: int = 5000
) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    offset = 0
    while len(rows) < max_rows:
        try:
            query = (
                supabase.table("application_rounds")
                .select("application_id, details")
                .eq("round_number", 3)
            )
            if offset == 0:
                query = query.limit(page_size)
            else:
                range_fn = getattr(query, "range", None)
                if not callable(range_fn):
                    break
                query = range_fn(offset, offset + page_size - 1)
            batch = query.execute().data or []
        except Exception as exc:
            if offset == 0:
                logger.warning("Worker could not list Round 3 rows: %s", exc)
            else:
                logger.debug("Worker pagination stopped at offset %s: %s", offset, exc)
            break
        if not isinstance(batch, list) or not batch:
            break
        rows.extend(row for row in batch if isinstance(row, dict))
        if len(batch) < page_size:
            break
        offset += page_size
    return rows[:max_rows]


def collect_candidate_refs(
    supabase: Any,
    *,
    settings: Any = None,
    now_dt: Optional[datetime] = None,
    limit: Optional[int] = None,
) -> List[Tuple[str, str]]:
    """Lists ``(application_id, question_id)`` pairs with pending work.

    Prefers the indexed Postgres ``round3_list_pending_refs`` RPC (using
    ``FOR UPDATE SKIP LOCKED``) to avoid scanning up to 5,000 full JSONB blobs.
    Falls back to the table scan only when the RPC is absent in tests or
    unmigrated deployments.
    """
    settings = settings or round3.get_settings()
    lease, max_attempts, batch = _worker_settings_values(settings)
    cap = max(1, int(limit)) if limit is not None else batch
    now_value = now_dt or datetime.now(timezone.utc)

    rpc = getattr(supabase, "rpc", None)
    if callable(rpc):
        try:
            rpc_res = rpc(
                "round3_list_pending_refs",
                {
                    "p_lease_seconds": int(lease),
                    "p_max_attempts": int(max_attempts),
                    "p_limit": int(cap),
                },
            ).execute()
            rpc_rows = getattr(rpc_res, "data", None)
            if isinstance(rpc_rows, list):
                rpc_refs: List[Tuple[str, str]] = []
                for item in rpc_rows:
                    if not isinstance(item, dict):
                        continue
                    app_id = str(item.get("application_id") or "").strip()
                    qid = str(item.get("question_id") or "").strip()
                    if app_id and qid:
                        rpc_refs.append((app_id, qid))
                        if len(rpc_refs) >= cap:
                            break
                return rpc_refs
        except Exception as exc:
            logger.debug("Indexed round3_list_pending_refs RPC unavailable: %s", exc)

    refs: List[Tuple[str, str]] = []
    for row in _fetch_round3_rows(supabase):
        app_id = str(row.get("application_id") or "").strip()
        details = row.get("details")
        if not app_id or not isinstance(details, dict):
            continue
        answers = details.get("answers")
        if not isinstance(answers, dict):
            continue
        for qid, record in answers.items():
            if not isinstance(record, dict):
                continue
            state = _claim_state(record, now_value, lease, max_attempts)
            if state is None:
                continue
            refs.append((app_id, str(qid)))
            if len(refs) >= cap:
                return refs
    return refs


def _read_round_details(supabase: Any, application_id: str) -> Dict[str, Any]:
    row = round3._round3_round_row(supabase, application_id)
    details = row.get("details") if isinstance(row, dict) else {}
    return details if isinstance(details, dict) else {}


def _read_answer_record(
    supabase: Any, application_id: str, question_id: str
) -> Optional[Dict[str, Any]]:
    details = _read_round_details(supabase, application_id)
    answers = details.get("answers")
    if not isinstance(answers, dict):
        return None
    record = answers.get(question_id)
    return record if isinstance(record, dict) else None


def _merge_worker_answer(
    supabase: Any,
    application_id: str,
    question_id: str,
    record: Dict[str, Any],
) -> bool:
    """Persists one answer record without clobbering round-level metadata.

    Uses the atomic merge RPC when deployed. The pre-migration fallback only
    rewrites ``details["answers"]`` so ``round_status``, ``score`` and
    ``completed_at`` written by ``POST /submit`` survive.
    """
    merged = round3._merge_answer_into_details(
        supabase, application_id, question_id, record
    )
    if isinstance(merged, dict):
        return True
    try:
        res = (
            supabase.table("application_rounds")
            .select("details")
            .eq("application_id", application_id)
            .eq("round_number", 3)
            .limit(1)
            .execute()
        )
        rows = res.data or []
        if not rows or not isinstance(rows[0], dict):
            return False
        details = rows[0].get("details") or {}
        if not isinstance(details, dict):
            details = {}
        answers = details.get("answers")
        if not isinstance(answers, dict):
            answers = {}
        answers[question_id] = record
        details["answers"] = answers
        (
            supabase.table("application_rounds")
            .update({"details": details})
            .eq("application_id", application_id)
            .eq("round_number", 3)
            .execute()
        )
        return True
    except Exception as exc:
        logger.warning(
            "Worker could not persist answer %s/%s for %s: %s",
            question_id,
            record.get("evaluation_status"),
            application_id,
            exc,
        )
        return False


def _claim_answer(
    supabase: Any,
    application_id: str,
    question_id: str,
    record: Dict[str, Any],
    worker_id: str,
    now_dt: datetime,
) -> Optional[Dict[str, Any]]:
    """Writes the lease then verifies this worker still owns the record."""
    attempts = int(record.get("evaluation_attempts") or 0)
    now_iso = _iso(now_dt)
    claimed = dict(record)
    claimed.update(
        {
            "question_id": record.get("question_id") or question_id,
            "evaluation_status": round3.PROCESSING_ANSWER_STATUS,
            "evaluation_claimed_at": now_iso,
            "evaluation_claimed_by": worker_id,
            "evaluation_attempts": attempts + 1,
            "processing_started_at": now_iso,
        }
    )
    claimed.pop("evaluation_retry_after", None)
    if not _merge_worker_answer(supabase, application_id, question_id, claimed):
        return None
    fresh = _read_answer_record(supabase, application_id, question_id)
    if not isinstance(fresh, dict):
        return None
    if str(fresh.get("evaluation_status") or "").strip().lower() != round3.PROCESSING_ANSWER_STATUS:
        return None
    if fresh.get("evaluation_claimed_by") != worker_id:
        return None
    if fresh.get("evaluation_claimed_at") != now_iso:
        return None
    if _answer_identity(fresh) != _answer_identity(record):
        return None
    return fresh


def _release_claim(
    supabase: Any,
    application_id: str,
    question_id: str,
    claimed: Dict[str, Any],
    worker_id: str,
    *,
    error: str = "",
) -> bool:
    """Returns a transiently failed answer to the queue with backoff."""
    fresh = _read_answer_record(supabase, application_id, question_id)
    if not isinstance(fresh, dict):
        return False
    if fresh.get("evaluation_claimed_by") != worker_id:
        return False
    if fresh.get("evaluation_claimed_at") != claimed.get("evaluation_claimed_at"):
        return False
    if _answer_identity(fresh) != _answer_identity(claimed):
        return False
    attempts = int(fresh.get("evaluation_attempts") or 1)
    released = dict(fresh)
    released["evaluation_status"] = round3.ACCEPTED_ANSWER_STATUS
    released.pop("evaluation_claimed_at", None)
    released.pop("evaluation_claimed_by", None)
    released.pop("processing_started_at", None)
    retry_after = datetime.now(timezone.utc) + timedelta(
        seconds=min(300, 10 * max(1, attempts))
    )
    released["evaluation_retry_after"] = _iso(retry_after)
    if error:
        released["evaluation_last_error"] = error[:500]
    return _merge_worker_answer(supabase, application_id, question_id, released)


def _make_practice_unavailable_result(duration: float) -> Dict[str, Any]:
    result = round3._make_hr_unavailable(
        "We could not verify your practice answer because the speech service "
        "was unavailable. Please continue with the interview.",
        duration_sec=duration,
        status="unavailable",
        reason_code="stt_unavailable",
    )
    result["is_practice"] = True
    return result


def _make_exhausted_result(record: Dict[str, Any], *, error: str = "") -> Dict[str, Any]:
    duration = _duration_sec(record)
    if _is_practice(record):
        return _make_practice_unavailable_result(duration)
    result = round3._make_hr_unavailable(
        "AI evaluation could not be completed. The recording was saved for recruiter review.",
        duration_sec=duration,
        status="unavailable",
        reason_code="evaluator_unavailable",
    )
    result = round3._mark_evaluation_for_manual_review(result)
    if error:
        reasons = list(result.get("review_reasons") or [])
        if "evaluation_failed" not in reasons:
            reasons.append("evaluation_failed")
        result["review_reasons"] = reasons
    return result


def _make_missing_audio_result(record: Dict[str, Any]) -> Dict[str, Any]:
    duration = _duration_sec(record)
    if _is_practice(record):
        result = round3._make_hr_unavailable(
            "We could not verify your practice answer because the recording was "
            "not available.",
            duration_sec=duration,
            status="unavailable",
            reason_code="no_recording",
        )
        result["is_practice"] = True
        return result
    result = round3._make_hr_unavailable(
        "The recording could not be retrieved for evaluation.",
        duration_sec=duration,
        status="unavailable",
        reason_code="evaluator_unavailable",
    )
    result = round3._mark_evaluation_for_manual_review(result)
    reasons = list(result.get("review_reasons") or [])
    if "audio_unavailable" not in reasons:
        reasons.append("audio_unavailable")
    result["review_reasons"] = reasons
    return result


def evaluate_answer_record(
    supabase: Any,
    record: Dict[str, Any],
    *,
    settings: Any = None,
) -> Tuple[str, Optional[Dict[str, Any]]]:
    """Evaluates one claimed record.

    Returns ``(outcome, eval_result)`` where outcome is ``done`` or ``retry``
    (transient failure that should go back to the queue with backoff).
    """
    settings = settings or round3.get_settings()
    question_id = str(record.get("question_id") or "")
    audio_path = str(record.get("audio_storage_path") or "").strip()
    duration = _duration_sec(record)
    is_practice = _is_practice(record, question_id)
    if not round3._is_durable_audio_path(audio_path):
        return "done", _make_missing_audio_result(record)

    try:
        audio_bytes = round3.download_audio(audio_path)
    except Exception as exc:
        logger.warning(
            "Worker could not download Round 3 audio %s (question=%s): %s",
            audio_path,
            question_id,
            exc,
        )
        return "retry", None
    mime_type = round3._audio_mime_for_path(audio_path)

    if is_practice:
        stt_timeout, stt_attempts = round3._round3_stt_budget(settings)
        eval_result = round3._run_practice_stt_check(
            audio_bytes,
            mime_type,
            duration,
            timeout=stt_timeout,
            max_attempts=stt_attempts,
        )
        eval_result = dict(eval_result or {})
        eval_result["is_practice"] = True
        status = str(eval_result.get("evaluation_status") or "").strip().lower()
        if status == "unavailable" and bool(eval_result.get("retryable")):
            return "retry", eval_result
        return "done", eval_result

    prompt_text = str(record.get("question_prompt") or "").strip()
    if not prompt_text:
        prompt_text = str(
            (round3.ALL_HR_QUESTIONS_FLAT.get(question_id) or {}).get("prompt")
            or ""
        )
    category_text = str(record.get("question_category") or "").strip()
    if not category_text:
        category_text = str(
            (round3.ALL_HR_QUESTIONS_FLAT.get(question_id) or {}).get("category")
            or "behavioral"
        )
    eval_result = round3._evaluate_answer_with_ai(
        audio_bytes,
        mime_type,
        prompt_text,
        category_text,
        duration,
    )
    if not isinstance(eval_result, dict):
        raise RuntimeError("Evaluator returned no result.")
    eval_result = round3._mark_evaluation_for_manual_review(
        eval_result, audio_storage_path=audio_path
    )
    return "done", eval_result


def _attempt_is_abandoned(supabase: Any, attempt_id: str) -> bool:
    if not attempt_id:
        return False
    try:
        res = (
            supabase.table("hr_attempts")
            .select("status")
            .eq("id", attempt_id)
            .limit(1)
            .execute()
        )
        rows = res.data or []
        if rows and isinstance(rows[0], dict):
            status = str(rows[0].get("status") or "").strip().lower()
            return status in _TERMINAL_ATTEMPT_STATUSES
    except Exception:
        return False
    return False


def _attempt_is_locked(supabase: Any, attempt_id: str, details: Dict[str, Any]) -> bool:
    if details.get("completed_at"):
        return True
    if not attempt_id:
        return False
    try:
        res = (
            supabase.table("hr_attempts")
            .select("status, completed_at")
            .eq("id", attempt_id)
            .limit(1)
            .execute()
        )
        rows = res.data or []
        if rows and isinstance(rows[0], dict):
            row = rows[0]
            return (
                str(row.get("status") or "").strip().lower() == "completed"
                or bool(row.get("completed_at"))
            )
    except Exception:
        return False
    return False


def _commit_evaluation(
    supabase: Any,
    application_id: str,
    question_id: str,
    claimed: Dict[str, Any],
    eval_result: Dict[str, Any],
    *,
    worker_id: str,
) -> bool:
    """Commits an evaluation only if the capture and attempt are still valid."""
    details = _read_round_details(supabase, application_id)
    answers = details.get("answers")
    fresh = answers.get(question_id) if isinstance(answers, dict) else None
    if not isinstance(fresh, dict):
        logger.info(
            "Discarding stale Round 3 evaluation for %s/%s: answer removed",
            application_id,
            question_id,
        )
        return False
    identity_changed = _answer_identity(fresh) != _answer_identity(claimed)
    if identity_changed:
        logger.info(
            "Discarding stale Round 3 evaluation for %s/%s: capture superseded",
            application_id,
            question_id,
        )
        return False
    if str(fresh.get("evaluation_status") or "").strip().lower() != round3.PROCESSING_ANSWER_STATUS:
        logger.info(
            "Discarding stale Round 3 evaluation for %s/%s: status=%s",
            application_id,
            question_id,
            fresh.get("evaluation_status"),
        )
        return False
    if fresh.get("evaluation_claimed_by") != worker_id:
        return False
    if fresh.get("evaluation_claimed_at") != claimed.get("evaluation_claimed_at"):
        return False

    attempt_id = str(claimed.get("attempt_id") or application_id)
    if _attempt_is_abandoned(supabase, attempt_id):
        logger.info(
            "Discarding Round 3 evaluation for %s/%s: attempt %s is no longer active",
            application_id,
            question_id,
            attempt_id,
        )
        return False
    reconducted_at = round3._parse_iso_utc(details.get("reconducted_at"))
    submitted_at = round3._parse_iso_utc(claimed.get("submitted_at"))
    if (
        reconducted_at is not None
        and submitted_at is not None
        and submitted_at < reconducted_at
    ):
        logger.info(
            "Discarding stale Round 3 evaluation for %s/%s: attempt was reconducted",
            application_id,
            question_id,
        )
        return False

    now_str = datetime.now(timezone.utc).isoformat()
    updated = round3._apply_eval_to_record(fresh, eval_result, now_str=now_str)
    updated.pop("processing_started_at", None)
    updated.pop("evaluation_retry_after", None)
    updated.pop("evaluation_last_error", None)
    updated["question_id"] = updated.get("question_id") or question_id
    updated.setdefault("attempt_id", claimed.get("attempt_id"))
    updated.setdefault("client_answer_id", claimed.get("client_answer_id"))
    updated.setdefault("submitted_at", claimed.get("submitted_at"))
    updated.setdefault("audio_storage_path", claimed.get("audio_storage_path"))
    updated.setdefault("audio_duration_sec", claimed.get("audio_duration_sec"))
    if not updated.get("question_prompt"):
        updated["question_prompt"] = claimed.get("question_prompt") or (
            round3.ALL_HR_QUESTIONS_FLAT.get(question_id) or {}
        ).get("prompt") or ""
    if not updated.get("question_category"):
        updated["question_category"] = claimed.get("question_category") or (
            round3.ALL_HR_QUESTIONS_FLAT.get(question_id) or {}
        ).get("category") or "behavioral"
    updated["is_practice"] = bool(
        _is_practice(
            {
                **updated,
                "question_category": updated.get("question_category"),
            },
            question_id,
        )
    )

    if not _merge_worker_answer(supabase, application_id, question_id, updated):
        return False

    hr_row = round3._hr_answer_row_from_record(
        attempt_id, question_id, updated
    )
    if hr_row:
        try:
            round3._write_hr_answer_row(supabase, hr_row)
        except Exception as exc:
            # The answer record in details is authoritative; the insert-only
            # backfill and finalizer can repair a missing table row.
            logger.warning(
                "Worker could not write hr_answers row for %s/%s: %s",
                attempt_id,
                question_id,
                exc,
            )
    return True


def _maybe_finalize_attempt(
    supabase: Any,
    application_id: str,
    *,
    attempt_id: Optional[str] = None,
    allow_completed_recompute: bool = False,
) -> Optional[Dict[str, Any]]:
    row = round3._round3_round_row(supabase, application_id)
    details = row.get("details") if isinstance(row, dict) else {}
    if not isinstance(details, dict):
        details = {}
    resolved_attempt_id = str(attempt_id or details.get("attempt_id") or application_id)
    if not _attempt_is_locked(supabase, resolved_attempt_id, details):
        return None
    eval_status = str(details.get("evaluation_status") or "").strip().lower()
    if eval_status != "processing" and not allow_completed_recompute:
        return None
    _details, answers_map = round3._load_attempt_answers(
        supabase, resolved_attempt_id, application_id, details=details
    )
    pending = [
        qid
        for qid, answer in answers_map.items()
        if isinstance(answer, dict) and round3._answer_is_pending(answer)
    ]
    if pending:
        return None
    try:
        return round3._finalize_round3_attempt(
            supabase, resolved_attempt_id, application_id
        )
    except Exception as exc:
        logger.exception(
            "Worker could not finalize Round 3 attempt %s: %s",
            resolved_attempt_id,
            exc,
        )
        return None


def _finalize_exhausted(
    supabase: Any,
    application_id: str,
    question_id: str,
    record: Dict[str, Any],
    worker_id: str,
    now_dt: datetime,
) -> str:
    claimed = _claim_answer(
        supabase, application_id, question_id, record, worker_id, now_dt
    )
    if claimed is None:
        return "skipped"
    eval_result = _make_exhausted_result(
        claimed, error=str(claimed.get("evaluation_last_error") or "")
    )
    if not _commit_evaluation(
        supabase,
        application_id,
        question_id,
        claimed,
        eval_result,
        worker_id=worker_id,
    ):
        return "discarded"
    _maybe_finalize_attempt(
        supabase,
        application_id,
        attempt_id=str(claimed.get("attempt_id") or application_id),
        allow_completed_recompute=_is_practice(claimed, question_id)
        and str(eval_result.get("evaluation_status") or "").lower() == "no_speech",
    )
    return "exhausted"


def process_candidate(
    supabase: Any,
    application_id: str,
    question_id: str,
    *,
    worker_id: Optional[str] = None,
    settings: Any = None,
    now_dt: Optional[datetime] = None,
) -> str:
    """Claims and evaluates one queued answer. Safe to call concurrently."""
    settings = settings or round3.get_settings()
    worker_id = worker_id or make_worker_id()
    lease, max_attempts, _batch = _worker_settings_values(settings)
    now_value = now_dt or datetime.now(timezone.utc)
    record = _read_answer_record(supabase, application_id, question_id)
    if not isinstance(record, dict):
        return "skipped"
    state = _claim_state(record, now_value, lease, max_attempts)
    if state is None:
        return "skipped"
    if state == "exhausted":
        return _finalize_exhausted(
            supabase, application_id, question_id, record, worker_id, now_value
        )

    claimed = _claim_answer(
        supabase, application_id, question_id, record, worker_id, now_value
    )
    if claimed is None:
        return "skipped"
    attempts = int(claimed.get("evaluation_attempts") or 1)

    try:
        outcome, eval_result = evaluate_answer_record(
            supabase, claimed, settings=settings
        )
    except Exception as exc:
        logger.exception(
            "Round 3 evaluation crashed for %s/%s (attempt %s): %s",
            application_id,
            question_id,
            attempts,
            exc,
        )
        outcome, eval_result = "retry", None

    if outcome == "retry":
        if attempts < max_attempts:
            _release_claim(
                supabase,
                application_id,
                question_id,
                claimed,
                worker_id,
                error="transient_evaluation_failure",
            )
            return "retried"
        eval_result = _make_exhausted_result(claimed)
        outcome = "done"

    if not isinstance(eval_result, dict):
        eval_result = _make_exhausted_result(claimed)

    committed = _commit_evaluation(
        supabase,
        application_id,
        question_id,
        claimed,
        eval_result,
        worker_id=worker_id,
    )
    if not committed:
        return "discarded"
    _maybe_finalize_attempt(
        supabase,
        application_id,
        attempt_id=str(claimed.get("attempt_id") or application_id),
        allow_completed_recompute=_is_practice(claimed, question_id)
        and str(eval_result.get("evaluation_status") or "").lower() == "no_speech",
    )
    return "evaluated"


def process_pending_answers(
    supabase: Any = None,
    *,
    worker_id: Optional[str] = None,
    limit: Optional[int] = None,
    settings: Any = None,
) -> Dict[str, int]:
    """Synchronously processes one batch of queued answers."""
    settings = settings or round3.get_settings()
    supabase = supabase or round3.get_supabase()
    worker_id = worker_id or make_worker_id()
    results: Dict[str, int] = {}
    refs = collect_candidate_refs(supabase, settings=settings, limit=limit)
    for app_id, qid in refs:
        outcome = process_candidate(
            supabase, app_id, qid, worker_id=worker_id, settings=settings
        )
        results[outcome] = results.get(outcome, 0) + 1
    return results


_GLOBAL_WORKER_LOCK = threading.Lock()
_GLOBAL_WORKER: Optional["Round3Worker"] = None


def start_embedded_worker() -> "Round3Worker":
    """Starts (or returns) the single server-wide Round3Worker coordinator."""
    global _GLOBAL_WORKER
    with _GLOBAL_WORKER_LOCK:
        if (
            _GLOBAL_WORKER is not None
            and _GLOBAL_WORKER._thread is not None
            and _GLOBAL_WORKER._thread.is_alive()
        ):
            return _GLOBAL_WORKER
        worker = Round3Worker()
        worker.start()
        _GLOBAL_WORKER = worker
        return worker


def stop_embedded_worker(timeout: float = 10.0) -> None:
    """Stops the single server-wide Round3Worker coordinator if running."""
    global _GLOBAL_WORKER
    with _GLOBAL_WORKER_LOCK:
        worker = _GLOBAL_WORKER
        _GLOBAL_WORKER = None
    if worker is not None:
        worker.stop(timeout=timeout)


class Round3Worker:
    """Runs the Round 3 answer queue in a background thread pool."""

    def __init__(
        self,
        *,
        worker_id: Optional[str] = None,
        supabase: Any = None,
    ):
        self.settings = round3.get_settings()
        self.worker_id = worker_id or make_worker_id()
        self.supabase = supabase
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._executor: Optional[ThreadPoolExecutor] = None
        self._lock = threading.Lock()
        self._inflight: set = set()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        concurrency = max(
            1, int(getattr(self.settings, "round3_worker_concurrency", 2) or 2)
        )
        self._executor = ThreadPoolExecutor(
            max_workers=concurrency, thread_name_prefix="round3-eval"
        )
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="round3-worker", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        if self._executor is not None:
            try:
                self._executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def _run(self) -> None:
        poll_seconds = max(
            0.25,
            float(getattr(self.settings, "round3_worker_poll_seconds", 15.0) or 15.0),
        )
        logger.info("Round 3 background worker %s started", self.worker_id)
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as exc:
                logger.exception("Round 3 worker poll failed: %s", exc)
            self._stop.wait(poll_seconds)
        logger.info("Round 3 background worker %s stopped", self.worker_id)

    def poll_once(self) -> int:
        settings = round3.get_settings()
        supabase = self.supabase or round3.get_supabase()
        concurrency = max(
            1, int(getattr(settings, "round3_worker_concurrency", 2) or 2)
        )
        lease, max_attempts, batch = _worker_settings_values(settings)
        if self._executor is None:
            self._executor = ThreadPoolExecutor(
                max_workers=concurrency, thread_name_prefix="round3-eval"
            )
        with self._lock:
            if len(self._inflight) >= concurrency:
                return 0
        refs = collect_candidate_refs(supabase, settings=settings, limit=batch)
        submitted = 0
        for app_id, qid in refs:
            key = (app_id, qid)
            with self._lock:
                if key in self._inflight:
                    continue
                if len(self._inflight) >= concurrency:
                    break
                self._inflight.add(key)
            try:
                future = self._executor.submit(
                    process_candidate,
                    supabase,
                    app_id,
                    qid,
                    worker_id=self.worker_id,
                    settings=settings,
                )
            except Exception:
                with self._lock:
                    self._inflight.discard(key)
                raise
            future.add_done_callback(lambda fut, k=key: self._task_done(k, fut))
            submitted += 1
        return submitted

    def _task_done(self, key: Tuple[str, str], future: Any) -> None:
        with self._lock:
            self._inflight.discard(key)
        try:
            future.result()
        except Exception as exc:
            logger.exception("Round 3 worker task failed for %s: %s", key, exc)


def run_worker_forever() -> None:
    """Runs the queue until interrupted (used by ``python -m backend.worker``)."""
    worker = Round3Worker()
    worker.start()
    try:
        while worker._thread is not None and worker._thread.is_alive():
            worker._thread.join(timeout=1.0)
    except KeyboardInterrupt:
        pass
    finally:
        worker.stop()

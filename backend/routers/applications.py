import threading
import time
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status

from backend.core.config import get_settings
from backend.core.security import get_current_user, require_candidate, require_recruiter
from backend.schemas.application import CodeRunRequest, QuizSubmission, ReportIssueRequest, ReconductRoundRequest
from backend.services.applications import (
    create_application,
    delete_application,
    get_application_detail,
    list_candidate_applications,
    reconduct_application_round,
    report_application_issue,
    resume_signed_url,
    withdraw_application,
)
from backend.services.quiz_service import (
    get_quiz_for_application,
    get_quiz_status_for_application,
    run_code_for_question,
    start_quiz_for_application,
    submit_quiz_for_application,
)
from backend.services.storage import validate_resume_upload

router = APIRouter(prefix="/applications", tags=["applications"])

_APP_RATE_LIMIT_LOCK = threading.Lock()
_APP_RATE_LIMIT_STORE: dict[str, list[float]] = {}
_CODE_RUN_RATE_LIMIT_STORE: dict[str, list[float]] = {}
_APP_RATE_LIMIT_LAST_SWEEP = 0.0
APP_RATE_WINDOW_SECONDS = 60.0
MAX_APPLICATION_UPLOADS_PER_MINUTE = 10
MAX_CODE_RUNS_PER_MINUTE = 20
_APP_RATE_MAX_KEYS = 5000


def _enforce_app_rate_limit(
    store: dict[str, list[float]],
    user_key: str,
    limit: int,
    detail: str,
) -> None:
    global _APP_RATE_LIMIT_LAST_SWEEP
    now = time.time()
    with _APP_RATE_LIMIT_LOCK:
        if now - _APP_RATE_LIMIT_LAST_SWEEP >= APP_RATE_WINDOW_SECONDS:
            _APP_RATE_LIMIT_LAST_SWEEP = now
            for target_store in (_APP_RATE_LIMIT_STORE, _CODE_RUN_RATE_LIMIT_STORE):
                stale = [
                    k
                    for k, hits in target_store.items()
                    if not hits or now - hits[-1] >= APP_RATE_WINDOW_SECONDS
                ]
                for k in stale:
                    target_store.pop(k, None)
                overflow = len(target_store) - _APP_RATE_MAX_KEYS
                if overflow > 0:
                    oldest = sorted(
                        target_store.items(),
                        key=lambda item: item[1][-1] if item[1] else 0.0,
                    )[:overflow]
                    for k, _hits in oldest:
                        target_store.pop(k, None)

        hits = [t for t in store.get(user_key, []) if now - t < APP_RATE_WINDOW_SECONDS]
        if len(hits) >= limit:
            store[user_key] = hits
            retry_after = max(1, int(APP_RATE_WINDOW_SECONDS - (now - hits[0])) + 1)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=detail,
                headers={"Retry-After": str(retry_after)},
            )
        hits.append(now)
        store[user_key] = hits


@router.post("")
async def submit_application(
    role_id: Annotated[str, Form()],
    file: Annotated[UploadFile, File()],
    user: dict = Depends(require_candidate),
) -> dict:
    _enforce_app_rate_limit(
        _APP_RATE_LIMIT_STORE,
        str(user.get("user_id") or "anonymous"),
        MAX_APPLICATION_UPLOADS_PER_MINUTE,
        "Too many application uploads in a short period. Please wait a moment and try again.",
    )
    filename = file.filename or "resume"
    max_bytes = get_settings().max_upload_mb * 1024 * 1024
    # Read at most one byte past the limit: an oversized (or chunked, and so
    # unbounded) upload must not be buffered in memory just to reject it.
    file_bytes = await file.read(max_bytes + 1)
    _, content_type = validate_resume_upload(filename, file_bytes)
    return await create_application(
        candidate=user,
        role_id=role_id,
        filename=filename,
        file_bytes=file_bytes,
        content_type=content_type,
    )


@router.get("/me")
def my_applications(user: dict = Depends(require_candidate)) -> dict:
    items = list_candidate_applications(user["user_id"])
    return {"items": items, "total": len(items)}


@router.get("/{application_id}")
def application_detail(
    application_id: str,
    user: dict = Depends(get_current_user),
) -> dict:
    return get_application_detail(application_id, user, recruiter_view=False)


@router.get("/{application_id}/analysis")
def application_analysis(
    application_id: str,
    user: dict = Depends(get_current_user),
) -> dict:
    detail = get_application_detail(application_id, user, recruiter_view=False)
    return {
        "application": detail["application"],
        "analysis": detail["analysis"],
        "rounds": detail["rounds"],
    }


@router.get("/{application_id}/resume-url")
def application_resume_url(
    application_id: str,
    user: dict = Depends(get_current_user),
) -> dict:
    return resume_signed_url(application_id, user, recruiter_view=False)


@router.delete("/{application_id}")
def delete_my_application(
    application_id: str,
    user: dict = Depends(require_candidate),
) -> dict:
    return delete_application(application_id, user)


@router.post("/{application_id}/withdraw")
def withdraw(
    application_id: str,
    user: dict = Depends(require_candidate),
) -> dict:
    return withdraw_application(application_id, user)


@router.get("/{application_id}/round-2")
def get_round_2(
    application_id: str,
    user: dict = Depends(require_candidate),
) -> dict:
    return get_quiz_for_application(application_id, user)


@router.get("/{application_id}/round-2/status")
def get_round_2_status(
    application_id: str,
    user: dict = Depends(require_candidate),
) -> dict:
    return get_quiz_status_for_application(application_id, user)


@router.post("/{application_id}/round-2/start")
def start_round_2(
    application_id: str,
    user: dict = Depends(require_candidate),
) -> dict:
    return start_quiz_for_application(application_id, user)


@router.post("/{application_id}/round-2/submit")
def submit_round_2(
    application_id: str,
    payload: QuizSubmission,
    user: dict = Depends(require_candidate),
) -> dict:
    return submit_quiz_for_application(
        application_id=application_id,
        candidate_user=user,
        answers=payload.answers,
        proctoring_log=payload.proctoring_log,
        package_id=payload.package_id,
    )


@router.post("/{application_id}/round-2/run-code")
def run_quiz_code(
    application_id: str,
    payload: CodeRunRequest,
    user: dict = Depends(require_candidate),
) -> dict:
    _enforce_app_rate_limit(
        _CODE_RUN_RATE_LIMIT_STORE,
        str(user.get("user_id") or "anonymous"),
        MAX_CODE_RUNS_PER_MINUTE,
        "Too many code executions in a short period. Please wait a moment and try again.",
    )
    return run_code_for_question(
        application_id=application_id,
        candidate_user=user,
        question_id=payload.question_id,
        language=payload.language,
        code=payload.code,
        package_id=payload.package_id,
    )


@router.post("/{application_id}/report-issue")
def report_issue(
    application_id: str,
    payload: ReportIssueRequest,
    user: dict = Depends(get_current_user),
) -> dict:
    return report_application_issue(
        application_id=application_id,
        round_number=payload.round_number,
        issue_type=payload.issue_type,
        description=payload.description,
        user=user,
    )


@router.post("/{application_id}/reconduct-round")
def reconduct_round(
    application_id: str,
    payload: ReconductRoundRequest,
    user: dict = Depends(require_recruiter),
) -> dict:
    return reconduct_application_round(
        application_id=application_id,
        round_number=payload.round_number,
        reason=payload.reason,
        recruiter=user,
    )

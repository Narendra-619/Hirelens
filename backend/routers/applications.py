from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, UploadFile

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


@router.post("")
async def submit_application(
    role_id: Annotated[str, Form()],
    file: Annotated[UploadFile, File()],
    user: dict = Depends(require_candidate),
) -> dict:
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
async def my_applications(user: dict = Depends(require_candidate)) -> dict:
    items = list_candidate_applications(user["user_id"])
    return {"items": items, "total": len(items)}


@router.get("/{application_id}")
async def application_detail(
    application_id: str,
    user: dict = Depends(get_current_user),
) -> dict:
    return get_application_detail(application_id, user, recruiter_view=False)


@router.get("/{application_id}/analysis")
async def application_analysis(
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
async def application_resume_url(
    application_id: str,
    user: dict = Depends(get_current_user),
) -> dict:
    return resume_signed_url(application_id, user, recruiter_view=False)


@router.delete("/{application_id}")
async def delete_my_application(
    application_id: str,
    user: dict = Depends(require_candidate),
) -> dict:
    return delete_application(application_id, user)


@router.post("/{application_id}/withdraw")
async def withdraw(
    application_id: str,
    user: dict = Depends(require_candidate),
) -> dict:
    return withdraw_application(application_id, user)


@router.get("/{application_id}/round-2")
async def get_round_2(
    application_id: str,
    user: dict = Depends(require_candidate),
) -> dict:
    return get_quiz_for_application(application_id, user)


@router.get("/{application_id}/round-2/status")
async def get_round_2_status(
    application_id: str,
    user: dict = Depends(require_candidate),
) -> dict:
    return get_quiz_status_for_application(application_id, user)


@router.post("/{application_id}/round-2/start")
async def start_round_2(
    application_id: str,
    user: dict = Depends(require_candidate),
) -> dict:
    return start_quiz_for_application(application_id, user)


@router.post("/{application_id}/round-2/submit")
async def submit_round_2(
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
async def run_quiz_code(
    application_id: str,
    payload: CodeRunRequest,
    user: dict = Depends(require_candidate),
) -> dict:
    return run_code_for_question(
        application_id=application_id,
        candidate_user=user,
        question_id=payload.question_id,
        language=payload.language,
        code=payload.code,
        package_id=payload.package_id,
    )


@router.post("/{application_id}/report-issue")
async def report_issue(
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
async def reconduct_round(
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

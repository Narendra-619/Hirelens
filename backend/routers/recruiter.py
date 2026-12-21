from fastapi import APIRouter, Depends, Query

from backend.core.security import require_recruiter
from backend.schemas.application import (
    AdvanceRoundRequest,
    FinalInterviewRequest,
    NoteCreate,
    RejectWithFeedbackRequest,
    Round3DecisionRequest,
    StatusUpdate,
)
from backend.services.applications import (
    add_recruiter_note,
    extend_offer_to_candidate,
    get_application_detail,
    get_rejection_feedback_preview,
    list_candidate_complaints,
    list_recruiter_applications,
    promote_candidate_to_round_3,
    record_round3_decision,
    recruiter_stats,
    reject_candidate_with_feedback,
    resume_signed_url,
    schedule_final_interview_or_offer,
    update_application_status,
)

router = APIRouter(prefix="/recruiter", tags=["recruiter"])


@router.get("/applications")
async def applications(
    role_id: str | None = None,
    status: str | None = None,
    stage: str | None = None,
    search: str | None = None,
    proctor_severity: str | None = None,
    ats_band: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    user: dict = Depends(require_recruiter),
) -> dict:
    return list_recruiter_applications(
        role_id=role_id,
        decision_status=status,
        current_stage=stage,
        search=search,
        proctor_severity=proctor_severity,
        ats_band=ats_band,
        page=page,
        page_size=page_size,
    )


@router.get("/applications/{application_id}")
async def application_detail(
    application_id: str,
    user: dict = Depends(require_recruiter),
) -> dict:
    return get_application_detail(application_id, user, recruiter_view=True)


@router.patch("/applications/{application_id}/status")
async def change_status(
    application_id: str,
    payload: StatusUpdate,
    user: dict = Depends(require_recruiter),
) -> dict:
    return update_application_status(
        application_id,
        payload.status,
        user,
        reason=payload.reason,
        stage=payload.stage,
        override_reason=payload.override_reason,
    )


@router.patch("/applications/{application_id}/round3-decision")
async def round3_decision(
    application_id: str,
    payload: Round3DecisionRequest,
    user: dict = Depends(require_recruiter),
) -> dict:
    return record_round3_decision(
        application_id=application_id,
        recruiter=user,
        decision=payload.decision,
        reason=payload.reason,
        override_reason=payload.override_reason,
    )


@router.post("/applications/{application_id}/extend-offer")
async def extend_offer(
    application_id: str,
    payload: AdvanceRoundRequest,
    user: dict = Depends(require_recruiter),
) -> dict:
    return extend_offer_to_candidate(
        application_id=application_id,
        recruiter=user,
        reason=payload.reason,
    )


@router.post("/applications/{application_id}/final-interview")
async def invite_final_interview(
    application_id: str,
    payload: FinalInterviewRequest,
    user: dict = Depends(require_recruiter),
) -> dict:
    return schedule_final_interview_or_offer(
        application_id=application_id,
        recruiter=user,
        payload=payload,
    )


@router.get("/applications/{application_id}/rejection-feedback-preview")
async def preview_rejection_feedback(
    application_id: str,
    user: dict = Depends(require_recruiter),
) -> dict:
    return get_rejection_feedback_preview(application_id)


@router.post("/applications/{application_id}/reject-with-feedback")
async def reject_with_feedback(
    application_id: str,
    payload: RejectWithFeedbackRequest,
    user: dict = Depends(require_recruiter),
) -> dict:
    return reject_candidate_with_feedback(
        application_id=application_id,
        recruiter=user,
        payload=payload,
    )


@router.post("/applications/{application_id}/advance-to-round-3")
async def advance_to_round_3(
    application_id: str,
    payload: AdvanceRoundRequest,
    user: dict = Depends(require_recruiter),
) -> dict:
    return promote_candidate_to_round_3(
        application_id=application_id,
        recruiter=user,
        reason=payload.reason,
    )


@router.post("/applications/{application_id}/notes")
async def add_note(
    application_id: str,
    payload: NoteCreate,
    user: dict = Depends(require_recruiter),
) -> dict:
    return add_recruiter_note(application_id, user, payload.note)


@router.get("/applications/{application_id}/resume-url")
async def application_resume_url(
    application_id: str,
    user: dict = Depends(require_recruiter),
) -> dict:
    return resume_signed_url(application_id, user, recruiter_view=True)


@router.get("/complaints")
async def complaints(limit: int = 100, user: dict = Depends(require_recruiter)) -> dict:
    return list_candidate_complaints(limit=max(1, min(limit, 200)))


@router.get("/stats")
async def stats(user: dict = Depends(require_recruiter)) -> dict:
    return recruiter_stats()

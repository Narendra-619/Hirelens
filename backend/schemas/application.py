from typing import Any
from pydantic import BaseModel, Field


class StatusUpdate(BaseModel):
    status: str = Field(pattern="^(Submitted|Shortlisted|On Hold|Rejected|Withdrawn)$")
    stage: str | None = Field(default=None, pattern="^(ATS|Technical Quiz|Interview|Offer|Closed)$")
    reason: str | None = None
    override_reason: str | None = Field(default=None, max_length=2000)


class AdvanceRoundRequest(BaseModel):
    reason: str | None = None


class FinalInterviewRequest(BaseModel):
    interview_date: str = Field(default="", description="Target interview date, e.g. '2026-11-20'")
    interview_time: str = Field(default="", description="Target interview time, e.g. '10:00 AM IST'")
    interview_location: str = Field(default="", description="Office venue or virtual link")
    poc_name: str | None = None
    poc_email: str | None = None
    notes: str | None = None
    # Required when Round 3 is failing/missing or carries HIGH/CRITICAL risk.
    override_reason: str | None = Field(default=None, max_length=2000)


class Round3DecisionRequest(BaseModel):
    decision: str = Field(pattern="^(Passed|Failed)$")
    reason: str | None = Field(default=None, max_length=2000)
    override_reason: str | None = Field(default=None, max_length=2000)


class RejectWithFeedbackRequest(BaseModel):
    reason: str | None = None
    send_feedback_email: bool = True
    strengths: list[str] | None = None
    growth_areas: list[str] | None = None
    recruiter_note: str | None = None


class NoteCreate(BaseModel):
    note: str = Field(min_length=1, max_length=5000)


class QuizSubmission(BaseModel):
    answers: dict[str, Any]
    proctoring_log: dict[str, Any] | None = None
    # Identifies the exact package the candidate loaded. When a concurrent
    # generation replaced the active package, the submission is scored against
    # this snapshot instead of silently using different questions.
    package_id: str | None = None


class CodeRunRequest(BaseModel):
    question_id: str
    language: str = "javascript"
    code: str
    package_id: str | None = None


class ReportIssueRequest(BaseModel):
    # 0 is a general complaint from the candidate dashboard. Rounds 1-3 map to
    # a specific round; out-of-range values used to write against no round row.
    round_number: int = Field(default=0, ge=0, le=3)
    issue_type: str = Field(default="technical_issue", max_length=60)
    description: str = Field(min_length=5, max_length=2000)


class ReconductRoundRequest(BaseModel):
    # Reconduction is only implemented for the quiz (2) and HR interview (3).
    # Other values used to be accepted and returned success without doing work.
    round_number: int = Field(default=2, ge=2, le=3)
    reason: str = Field(default="", max_length=1000)

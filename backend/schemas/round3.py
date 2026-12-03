"""Pydantic schemas for Round 3 proctoring and attempt endpoints."""

from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class ProctorEventItem(BaseModel):
    event_type: str = Field(..., min_length=1, description="e.g. FACE_MISSING, PHONE_DETECTED, TAB_SWITCH")
    severity: str = Field("LOW", description="SAFE, LOW, MEDIUM, HIGH, CRITICAL")
    duration_seconds: float = Field(0.0, ge=0.0)
    confidence: float = Field(1.0, ge=0.0, le=1.0)
    kind: str = Field("violation", description="violation, interval, direct, system")
    is_update: bool = False
    started_at: Optional[str] = None
    offset_seconds: float = Field(0.0, ge=0.0)
    question_id: Optional[str] = None
    meta: Optional[Dict[str, Any]] = Field(default_factory=dict)
    snapshot_path: Optional[str] = None


class ProctorEventBatchRequest(BaseModel):
    events: List[ProctorEventItem] = Field(..., max_length=100)


class ProctorEventResponse(BaseModel):
    id: str
    attempt_id: str
    event_type: str
    severity: str
    duration_seconds: float
    confidence: float
    kind: str
    is_update: bool = False
    timestamp: str
    offset_seconds: float
    question_id: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
    snapshot_url: Optional[str] = None


class ProctoringDetailResponse(BaseModel):
    attempt_id: str
    proctoring_risk_score: int
    proctoring_severity: str
    total_flags: int
    events: List[Dict[str, Any]]
    breakdown: Dict[str, Any]
    precheck_data: Dict[str, Any] = Field(default_factory=dict)

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, EmailStr

from backend.core.security import get_current_user
from backend.services.otp_service import (
    enforce_request_rate_limit,
    send_signup_otp,
    verify_signup_otp,
)

router = APIRouter(prefix="/auth", tags=["auth"])


class SendOtpPayload(BaseModel):
    email: EmailStr
    full_name: str = ""


class VerifyOtpPayload(BaseModel):
    email: EmailStr
    otp: str
    password: str | None = None
    full_name: str = ""


@router.get("/me")
async def me(user: dict = Depends(get_current_user)) -> dict:
    return {
        "id": user["user_id"],
        "email": user.get("email"),
        "full_name": user.get("full_name"),
        "role": user.get("role"),
        "is_active": user.get("is_active", True),
        "must_change_password": user.get("must_change_password", False),
    }


@router.post("/send-otp")
async def send_otp(payload: SendOtpPayload, request: Request) -> dict:
    # Unauthenticated endpoint: throttle per client address before any work is
    # done. ``request.client`` is already proxy-aware when the server runs with
    # trusted forwarded-header handling; the header is never parsed here.
    enforce_request_rate_limit(request.client.host if request.client else None)
    send_signup_otp(email=payload.email, full_name=payload.full_name)
    return {
        "success": True,
        "message": f"Verification code sent to {payload.email}.",
    }


@router.post("/verify-otp")
async def verify_otp(payload: VerifyOtpPayload) -> dict:
    return verify_signup_otp(
        email=payload.email,
        code=payload.otp,
        password=payload.password,
        full_name=payload.full_name,
    )

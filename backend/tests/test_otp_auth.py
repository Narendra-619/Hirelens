from unittest.mock import MagicMock, patch
import pytest
from fastapi import HTTPException

from backend.services.otp_service import _OTP_STORE, send_signup_otp, verify_signup_otp


def test_send_signup_otp_generates_and_stores_code():
    test_email = "test.otp.candidate@example.com"
    with patch("backend.services.otp_service.dispatch_otp_email") as mock_dispatch:
        mock_dispatch.return_value = True
        code = send_signup_otp(email=test_email, full_name="Test Candidate")
        assert len(code) == 6
        assert code.isdigit()
        assert test_email in _OTP_STORE
        assert _OTP_STORE[test_email]["code"] == code
        mock_dispatch.assert_called_once()


def test_verify_signup_otp_succeeds_and_confirms_user():
    test_email = "verify.candidate@example.com"
    with patch("backend.services.otp_service.dispatch_otp_email") as mock_dispatch:
        mock_dispatch.return_value = True
        code = send_signup_otp(email=test_email, full_name="Candidate")

    mock_supabase = MagicMock()
    mock_supabase.auth.admin.list_users.return_value = []
    mock_supabase.auth.admin.create_user.return_value = MagicMock(id="mock-user-123")

    with patch("backend.services.otp_service.get_supabase", return_value=mock_supabase):
        result = verify_signup_otp(
            email=test_email,
            code=code,
            password="SecurePassword123!",
            full_name="Candidate",
        )
        assert result["success"] is True
        assert result["confirmed"] is True
        assert test_email not in _OTP_STORE


def test_verify_signup_otp_fails_on_wrong_code():
    test_email = "wrong.code@example.com"
    with patch("backend.services.otp_service.dispatch_otp_email") as mock_dispatch:
        mock_dispatch.return_value = True
        send_signup_otp(email=test_email, full_name="Candidate")

    with pytest.raises(HTTPException) as exc_info:
        verify_signup_otp(email=test_email, code="000000")
    assert exc_info.value.status_code == 400
    assert "Incorrect verification code" in exc_info.value.detail


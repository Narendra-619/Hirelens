import pytest
from unittest.mock import patch, MagicMock
from backend.services.storage import purge_candidate_biometric_snapshots, upload_audio
from backend.services.email_service import send_round2_invitation_email, send_round_outcome_email


def test_upload_audio_retry_and_normalization():
    with patch("backend.services.storage.get_supabase") as mock_get_sb:
        mock_client = MagicMock()
        mock_get_sb.return_value = mock_client
        # Successful upload
        res = upload_audio("attempt1/audio/q1.webm", b"audio_bytes", "audio/webm;codecs=opus")
        assert res == "attempt1/audio/q1.webm"
        mock_client.storage.from_().upload.assert_called_with(
            "attempt1/audio/q1.webm",
            b"audio_bytes",
            {"content-type": "audio/webm", "upsert": "true"},
        )


def test_purge_candidate_biometric_snapshots():
    with patch("backend.services.storage.get_supabase") as mock_get_sb:
        mock_client = MagicMock()
        mock_storage = MagicMock()
        mock_client.storage.from_.return_value = mock_storage
        mock_storage.list.return_value = [
            {"name": "snap1.jpg"},
            {"name": "snap2.jpg"},
        ]
        mock_get_sb.return_value = mock_client

        purged_count = purge_candidate_biometric_snapshots("app-123", ["att-456"])
        assert purged_count > 0
        mock_storage.remove.assert_called()


def test_email_notifications_use_portal_not_direct_quiz_links():
    with patch("backend.services.email_service._dispatch_email", return_value=True) as mock_dispatch:
        send_round2_invitation_email(
            candidate_email="candidate@example.com",
            candidate_name="Alex Doe",
            role_title="Cloud DevOps Engineer",
            application_id="app-123",
            expires_at="2026-11-25T12:00:00Z",
        )
        assert mock_dispatch.called
        kwargs = mock_dispatch.call_args[1]
        text_body = kwargs["text_body"]
        html_body = kwargs["html_body"]

        # Crucial requirement: No direct quiz links leaking assessment tokens
        assert "/applications/app-123/quiz" not in text_body
        assert "/applications/app-123/quiz" not in html_body
        assert "/dashboard" in text_body
        assert "/dashboard" in html_body


def test_round_outcome_email_pass_and_fail():
    with patch("backend.services.email_service._dispatch_email", return_value=True) as mock_dispatch:
        # Pass outcome
        send_round_outcome_email(
            candidate_email="candidate@example.com",
            candidate_name="Alex Doe",
            role_title="Cloud DevOps Engineer",
            application_id="app-123",
            round_number=2,
            passed=True,
        )
        assert mock_dispatch.called
        kwargs = mock_dispatch.call_args[1]
        assert "passed" in kwargs["subject"].lower() or "cleared" in kwargs["subject"].lower()
        assert "/dashboard" in kwargs["text_body"]

        # Fail outcome
        send_round_outcome_email(
            candidate_email="candidate@example.com",
            candidate_name="Alex Doe",
            role_title="Cloud DevOps Engineer",
            application_id="app-123",
            round_number=2,
            passed=False,
            reason="Score below passing threshold.",
        )
        kwargs_fail = mock_dispatch.call_args[1]
        assert "Update" in kwargs_fail["subject"]
        assert "/dashboard" in kwargs_fail["text_body"]


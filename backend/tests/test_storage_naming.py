from datetime import datetime, timedelta, timezone

from backend.services.storage import (
    build_resume_filename,
    build_resume_storage_path,
    sanitize_candidate_name,
)


def test_resume_filename_uses_candidate_name_and_utc_timestamp():
    uploaded_at = datetime(2026, 11, 4, 6, 42, 12, tzinfo=timezone.utc)

    assert (
        build_resume_filename("Aarav Mehta", "resume.PDF", uploaded_at)
        == "Aarav_Mehta_2026-11-04_06-42-12Z.pdf"
    )


def test_resume_filename_converts_timestamp_to_utc():
    uploaded_at = datetime(
        2026,
        11,
        4,
        12,
        12,
        12,
        tzinfo=timezone(timedelta(hours=5, minutes=30)),
    )

    assert (
        build_resume_filename("Aarav Mehta", "resume.docx", uploaded_at)
        == "Aarav_Mehta_2026-11-04_06-42-12Z.docx"
    )


def test_resume_filename_treats_naive_timestamp_as_utc():
    uploaded_at = datetime(2026, 11, 4, 6, 42, 12)

    assert (
        build_resume_filename("Aarav Mehta", "resume.txt", uploaded_at)
        == "Aarav_Mehta_2026-11-04_06-42-12Z.txt"
    )


def test_candidate_name_is_sanitized():
    assert sanitize_candidate_name("  José / O'Neil  ") == "Jose_O_Neil"
    assert sanitize_candidate_name("../../Aarav") == "Aarav"
    assert sanitize_candidate_name("") == "candidate"
    assert sanitize_candidate_name(None) == "candidate"


def test_storage_path_keeps_candidate_and_application_folders():
    uploaded_at = datetime(2026, 11, 4, 6, 42, 12, tzinfo=timezone.utc)

    assert build_resume_storage_path(
        "candidate-id",
        "application-id",
        "Aarav Mehta",
        "resume.pdf",
        uploaded_at,
    ) == (
        "candidate-id/application-id/"
        "Aarav_Mehta_2026-11-04_06-42-12Z.pdf"
    )

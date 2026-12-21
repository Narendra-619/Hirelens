"""Retry safety for Round 3 answer uploads.

A candidate can lose the HTTP response after the server has already stored and
transcribed an answer (for example, a slow upload that exceeds the browser's
timeout). Retrying the same practice answer must return the stored result
instead of paying for a second upload/STT pass. A failed practice attempt
(no speech, STT outage) must still be re-recordable.
"""

from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest

from backend.routers import round3
from backend.routers.round3 import _stored_answer_is_final, submit_hr_answer
from backend.services import stt as stt_service
from backend.services.stt import STTError

ATTEMPT_ID = "att-1"
APPLICATION_ID = "app-1"


def _attempt():
    return {
        "id": ATTEMPT_ID,
        "application_id": APPLICATION_ID,
        "status": "in_progress",
    }


def _stored_practice(**overrides):
    answer = {
        "question_id": "q0",
        "question_prompt": "Practice question",
        "question_category": "practice",
        "is_practice": True,
        "evaluation_status": "practice",
        "audible": True,
        "transcript": "I am testing my microphone.",
        "scores": {},
        "audio_storage_path": f"{ATTEMPT_ID}/audio/q0.webm",
    }
    answer.update(overrides)
    return answer


def _audio(content_type="audio/webm"):
    return SimpleNamespace(file=BytesIO(b"x" * 1000), content_type=content_type)


def test_practice_retry_returns_stored_final_answer_without_reprocessing(monkeypatch):
    stored = _stored_practice()

    def fail_if_called(*args, **kwargs):
        raise AssertionError("a final practice retry must not upload or transcribe again")

    monkeypatch.setattr(round3, "_require_attempt_access", lambda *a, **k: _attempt())
    monkeypatch.setattr(round3, "get_supabase", lambda: object())
    monkeypatch.setattr(round3, "_find_stored_answer", lambda *a, **k: dict(stored))
    monkeypatch.setattr(
        round3,
        "create_signed_audio_url",
        lambda path: "https://example.test/audio.webm",
    )
    monkeypatch.setattr(round3, "upload_audio", fail_if_called)
    monkeypatch.setattr(round3, "transcribe_spoken_audio", fail_if_called)

    result = submit_hr_answer(
        ATTEMPT_ID,
        question_id="q0",
        duration_sec=30.0,
        audio=_audio(),
        user={"id": "candidate-1", "role": "candidate"},
    )

    assert result["duplicate"] is True
    assert result["evaluation"]["evaluation_status"] == "practice"
    assert result["evaluation"]["audible"] is True
    assert result["evaluation"]["transcript"] == stored["transcript"]


def test_stored_practice_answer_is_final_only_when_speech_was_heard():
    assert _stored_answer_is_final(_stored_practice(), is_practice=True) is True

    assert (
        _stored_answer_is_final(
            _stored_practice(
                evaluation_status="no_speech",
                audible=False,
                transcript="",
            ),
            is_practice=True,
        )
        is False
    )
    assert (
        _stored_answer_is_final(
            _stored_practice(evaluation_status="unavailable"),
            is_practice=True,
        )
        is False
    )


def test_stored_practice_answer_without_status_is_final_when_transcribed():
    legacy = _stored_practice()
    legacy.pop("evaluation_status")
    assert _stored_answer_is_final(legacy, is_practice=True) is True

    silent = _stored_practice(audible=False, transcript="")
    silent.pop("evaluation_status")
    assert _stored_answer_is_final(silent, is_practice=True) is False


def test_transcribe_audio_honors_the_upload_retry_budget(monkeypatch):
    settings = SimpleNamespace(
        deepgram_api_key="test-key",
        stt_model="nova-3",
        stt_language="en",
        stt_timeout_seconds=60.0,
        stt_max_attempts=3,
    )
    calls = []

    def fail(*args, **kwargs):
        calls.append((args, kwargs))
        raise httpx.TimeoutException("Deepgram timed out")

    monkeypatch.setattr(stt_service, "get_settings", lambda: settings)
    monkeypatch.setattr(stt_service, "_post_to_deepgram", fail)
    monkeypatch.setattr(stt_service.time, "sleep", lambda _seconds: None)

    with pytest.raises(STTError) as exc_info:
        stt_service.transcribe_audio(
            b"x" * 1000,
            "audio/webm",
            timeout=45.0,
            max_attempts=2,
        )

    assert len(calls) == 2
    assert calls[0][0][3] == 45.0
    assert "after 2 attempt(s)" in str(exc_info.value)

import hashlib
import json
from unittest.mock import MagicMock, patch
import pytest
from pydantic import BaseModel, Field

from backend.prompts import (
    ROUND1_PROMPT_VERSION,
    ROUND2_PROMPT_VERSION,
    ROUND3_PROMPT_VERSION,
    ResumeEvidenceExtractionOutput,
    AssessmentGenerationOutput,
    SpokenHREvaluationOutput,
)
from backend.utils.llm_client import (
    LLMError,
    LLMValidationError,
    LLMExecutionError,
    call_llm,
    _compute_input_hash,
    LLM_LOG_PATH,
)


class DummySchema(BaseModel):
    message: str
    code: int = 200
    tags: list[str] = Field(default_factory=list)


def test_input_hash_masks_pii():
    text = "Sensitive candidate resume with private phone +1-555-0199 and SSN 123-45-6789"
    audio_bytes = b"sample_audio_pcm_raw_recording_bytes"

    # Compute hash
    h1 = _compute_input_hash(text, (audio_bytes, "audio/webm"))
    h2 = _compute_input_hash(text, (audio_bytes, "audio/webm"))
    h_different = _compute_input_hash("different text", (audio_bytes, "audio/webm"))

    assert len(h1) == 64
    assert h1 == h2
    assert h1 != h_different
    # Ensure sensitive strings are not present in hash
    assert "Sensitive" not in h1
    assert "555-0199" not in h1


def test_call_llm_success_with_structured_output():
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = json.dumps({"message": "Success", "code": 100, "tags": ["a", "b"]})
    mock_client.models.generate_content.return_value = mock_response

    result = call_llm(
        prompt="Test prompt",
        response_model=DummySchema,
        models=["gemini-3.1-flash-lite"],
        temperature=0.0,
        purpose="unit_test_success",
        prompt_version="test-v1",
        client=mock_client,
    )

    assert result.model_used == "gemini-3.1-flash-lite"
    assert result.prompt_version == "test-v1"
    assert result.attempt_count == 1
    assert isinstance(result.parsed, DummySchema)
    assert result.parsed.message == "Success"
    assert result.parsed.code == 100
    assert result.parsed.tags == ["a", "b"]
    assert result.latency_ms >= 0

    # Verify structured output config was passed to Gemini SDK
    call_args = mock_client.models.generate_content.call_args
    assert call_args is not None
    config = call_args.kwargs.get("config")
    assert config is not None
    assert config.response_mime_type == "application/json"
    assert config.response_schema == DummySchema
    assert config.temperature == 0.0


def test_call_llm_retry_on_validation_failure():
    mock_client = MagicMock()
    
    # First model returns invalid JSON/schema, second returns valid schema
    invalid_resp = MagicMock()
    invalid_resp.text = '{"message": "Broken", "code": "NOT_AN_INT"}'
    
    valid_resp = MagicMock()
    valid_resp.text = '{"message": "Recovered", "code": 42, "tags": ["recovered"]}'

    mock_client.models.generate_content.side_effect = [invalid_resp, valid_resp]

    result = call_llm(
        prompt="Test retry prompt",
        response_model=DummySchema,
        models=["bad-model-1", "good-model-2"],
        purpose="unit_test_retry",
        prompt_version="test-v1",
        client=mock_client,
    )

    assert result.model_used == "good-model-2"
    assert result.attempt_count == 2
    assert result.parsed.message == "Recovered"
    assert result.parsed.code == 42


def test_call_llm_raises_validation_error_after_retry_fails():
    mock_client = MagicMock()
    invalid_resp = MagicMock()
    invalid_resp.text = '{"malformed": "json"'  # broken JSON

    mock_client.models.generate_content.return_value = invalid_resp

    with pytest.raises(LLMValidationError) as exc_info:
        call_llm(
            prompt="Test fail prompt",
            response_model=DummySchema,
            models=["bad-model-1", "bad-model-2"],
            purpose="unit_test_val_fail",
            prompt_version="test-v1",
            client=mock_client,
        )

    err = exc_info.value
    assert isinstance(err, LLMValidationError)
    assert err.model in ("bad-model-1", "bad-model-2")
    assert "unit_test_val_fail" in str(err)


def test_call_llm_logs_to_persistent_store():
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = json.dumps({"message": "Logged", "code": 200, "tags": ["log_test"]})
    mock_client.models.generate_content.return_value = mock_response

    prompt = "Unique test prompt for logging check"
    expected_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()

    result = call_llm(
        prompt=prompt,
        response_model=DummySchema,
        models=["gemini-3.5-flash"],
        purpose="audit_logging_check",
        prompt_version="log-v1",
        client=mock_client,
    )

    assert result.parsed.message == "Logged"
    assert LLM_LOG_PATH.exists()

    # Read last line in jsonl file
    with open(LLM_LOG_PATH, "r", encoding="utf-8") as f:
        lines = [line.strip() for line in f if line.strip()]

    matching = [json.loads(line) for line in lines if json.loads(line).get("purpose") == "audit_logging_check"]
    assert len(matching) >= 1
    last_log = matching[-1]

    assert last_log["purpose"] == "audit_logging_check"
    assert last_log["model_used"] == "gemini-3.5-flash"
    assert last_log["prompt_version"] == "log-v1"
    assert last_log["success"] is True
    assert last_log["input_hash"] == expected_hash
    # Crucially ensure raw prompt text is NOT stored in input_hash
    assert "Unique test prompt" not in last_log["input_hash"]


def test_call_llm_with_audio_attachment():
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.text = json.dumps({"transcript": "Candidate speech", "scores": {"overall": 88.0}})
    mock_client.models.generate_content.return_value = mock_response

    audio_bytes = b"fake_webm_audio_content"
    result = call_llm(
        prompt="Analyze speech",
        response_model=SpokenHREvaluationOutput,
        models=["gemini-2.5-flash"],
        audio=(audio_bytes, "audio/webm"),
        purpose="round3_hr_evaluation",
        prompt_version=ROUND3_PROMPT_VERSION,
        client=mock_client,
    )

    assert result.parsed.transcript == "Candidate speech"
    assert result.parsed.scores.overall == 88.0

    call_args = mock_client.models.generate_content.call_args
    contents = call_args.kwargs.get("contents")
    assert isinstance(contents, list)
    assert len(contents) == 2
    assert contents[0] == "Analyze speech"


def test_no_call_sites_import_gemini_sdk_directly():
    """Verifies that none of the 3 call sites import google.genai directly."""
    import inspect
    import backend.utils.ai_analyzer as a1
    import backend.services.quiz_service as a2
    import backend.routers.round3 as a3

    s1 = inspect.getsource(a1)
    s2 = inspect.getsource(a2)
    s3 = inspect.getsource(a3)

    assert "from google import genai" not in s1
    assert "from google.genai" not in s1
    assert "from google import genai" not in s2
    assert "from google.genai" not in s2
    assert "from google import genai" not in s3
    assert "from google.genai" not in s3


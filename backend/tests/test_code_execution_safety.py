"""Phase 1 safety regressions: no candidate code on the host, fail closed.

These tests do not need a Docker sandbox except where explicitly marked. They
pin the default configuration and the API behaviour when no runner is present.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import backend.services.applications as applications
import backend.services.quiz_generator as quiz_generator
import backend.services.quiz_service as quiz_service
from backend.core.config import Settings
from backend.services.code_runner import CodeExecutionDisabled


def _settings(**overrides):
    return Settings(
        _env_file=None,
        supabase_url="https://example.test",
        supabase_service_role_key="test-service-role-key",
        **overrides,
    )


class _FakeQuery:
    def __init__(self, client, table_name):
        self.client = client
        self.table_name = table_name

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, *_args, **_kwargs):
        return self

    def is_(self, *_args, **_kwargs):
        return self

    def neq(self, *_args, **_kwargs):
        return self

    def in_(self, *_args, **_kwargs):
        return self

    def order(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def update(self, payload):
        self.client.writes.append((self.table_name, "update", payload))
        return self

    def insert(self, payload):
        self.client.writes.append((self.table_name, "insert", payload))
        return self

    def upsert(self, payload, **_kwargs):
        self.client.writes.append((self.table_name, "upsert", payload))
        return self

    def delete(self):
        return self

    def execute(self):
        return SimpleNamespace(data=[])


class _FakeSupabase:
    def __init__(self):
        self.writes = []

    def table(self, name):
        return _FakeQuery(self, name)


def test_default_mode_is_disabled_in_development(monkeypatch):
    # The suite itself may run with CODE_EXECUTION_MODE=sandbox so integration
    # tests can execute. Remove the override to observe the real default.
    monkeypatch.delenv("CODE_EXECUTION_MODE", raising=False)
    settings = _settings(app_env="development")
    assert settings.code_execution_mode == "disabled"
    assert settings.code_execution_enabled is False


@pytest.mark.parametrize("mode", ["auto", "local_unsafe"])
def test_legacy_modes_never_enable_host_execution(mode):
    settings = _settings(app_env="development", code_execution_mode=mode)
    assert settings.code_execution_enabled is False


def test_local_harness_refuses_to_run_outside_container(monkeypatch):
    import backend.services.code_executor as code_executor

    monkeypatch.delenv("HIRELENS_SANDBOX_CONTAINER", raising=False)

    with pytest.raises(RuntimeError, match="outside the isolated sandbox"):
        code_executor.execute_code_submission_local(
            "python",
            "def solution():\n    return 1\n",
            [{"id": 1, "input": [], "expected": 1}],
        )

    with pytest.raises(RuntimeError, match="outside the isolated sandbox"):
        code_executor.run_reference_solution_local(
            "def solution():\n    return 1\n", [[]]
        )


def test_sandbox_mode_is_the_only_enabled_mode():
    settings = _settings(app_env="production", code_execution_mode="sandbox")
    assert settings.code_execution_enabled is True


def test_sandbox_mode_never_falls_back_to_host_runner(monkeypatch):
    import backend.services.code_runner as code_runner

    monkeypatch.setattr(
        code_runner,
        "get_settings",
        lambda: SimpleNamespace(
            code_execution_enabled=True,
            code_execution_mode="sandbox",
            code_execution_timeout_seconds=3.0,
            sandbox_docker_command="definitely-not-a-runner",
            sandbox_image="missing-image",
            sandbox_timeout_seconds=3.0,
            sandbox_memory_mb=128,
            sandbox_cpus=0.5,
            sandbox_pids_limit=32,
            sandbox_output_kb=8,
        ),
    )
    monkeypatch.setattr(
        code_runner,
        "_run_process",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("host runner must never be called")
        ),
        raising=False,
    )

    with pytest.raises(CodeExecutionDisabled):
        code_runner.execute_code_submission(
            "python",
            "def solution():\n    return 1\n",
            [{"id": 1, "input": [], "expected": 1}],
        )


def test_submit_without_sandbox_is_503_and_writes_nothing(monkeypatch):
    client = _FakeSupabase()
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: client)
    monkeypatch.setattr(
        quiz_service,
        "fetch_application",
        lambda application_id: {
            "id": application_id,
            "candidate_id": "cand-1",
            "decision_status": "Shortlisted",
            "job_role_id": "role-1",
            "overall_score": 90,
        },
    )
    monkeypatch.setattr(
        quiz_service, "fetch_role", lambda _role_id: {"title": "Engineer"}
    )
    monkeypatch.setattr(applications, "_fetch_profile", lambda _user_id: None)
    monkeypatch.setattr(
        quiz_service, "invalidate_application_list_cache", lambda: None
    )

    expires_at = (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat()
    assessment_started_at = datetime.now(timezone.utc).isoformat()
    assessment_expires_at = (
        datetime.now(timezone.utc) + timedelta(minutes=60)
    ).isoformat()
    details = {
        "expires_at": expires_at,
        "assessment_started_at": assessment_started_at,
        "assessment_expires_at": assessment_expires_at,
        "time_limit_minutes": 60,
        "threshold_score": 80,
        "questions": [
            {
                "id": "q_1",
                "type": "mcq",
                "difficulty": "easy",
                "points": 3,
                "options": ["a", "b", "c", "d"],
                "index": 1,
            },
            {
                "id": "code_1",
                "type": "coding",
                "difficulty": "easy",
                "points": 12,
                "index": 2,
            },
        ],
        "solutions": {
            "q_1": {"correct_index": 0},
            "code_1": {"type": "coding", "test_cases": [], "hidden_test_cases": []},
        },
    }
    package = {
        "questions": details["questions"],
        "solutions": details["solutions"],
        "round": {"details": details, "round_status": "In Progress"},
    }
    monkeypatch.setattr(
        quiz_service,
        "_resolve_package_snapshot",
        lambda *_a, **_k: (package, details, False),
    )
    monkeypatch.setattr(
        quiz_service,
        "ensure_code_execution_available",
        lambda: (_ for _ in ()).throw(
            CodeExecutionDisabled("sandbox unavailable for test")
        ),
        raising=False,
    )

    with pytest.raises(HTTPException) as excinfo:
        quiz_service.submit_quiz_for_application(
            "app-1",
            {"user_id": "cand-1"},
            {"mcq": {"q_1": 0}, "coding": {}},
        )

    assert excinfo.value.status_code == 503
    assert client.writes == []


def test_runner_failure_propagates_from_generation(monkeypatch):
    monkeypatch.setattr(
        quiz_service,
        "get_settings",
        lambda: SimpleNamespace(gemini_api_key="test-key", gemini_model="test-model"),
    )
    monkeypatch.setattr(quiz_service, "_get_role_blueprint", lambda _title: {})
    monkeypatch.setattr(
        quiz_service, "_prior_question_stems_for_role", lambda _app_id: []
    )
    # The runner was healthy when generation started; it fails mid-call.
    monkeypatch.setattr(quiz_service, "ensure_code_execution_available", lambda: None)

    def _raise(**_kwargs):
        raise CodeExecutionDisabled("sandbox disappeared mid-generation")

    monkeypatch.setattr(
        quiz_generator, "generate_dynamic_assessment_parallel", _raise
    )

    with pytest.raises(CodeExecutionDisabled):
        quiz_service._generate_dynamic_questions_via_gemini(
            role_title="Engineer",
            role_description="Build things",
            skills_required=["Python"],
            application_id="app-1",
        )


def test_pregeneration_marks_runner_unavailable(monkeypatch):
    client = _FakeSupabase()
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: client)
    monkeypatch.setattr(
        quiz_service,
        "fetch_application",
        lambda application_id: {
            "id": application_id,
            "candidate_id": "cand-1",
            "decision_status": "Shortlisted",
            "job_role_id": "role-1",
        },
    )
    monkeypatch.setattr(
        quiz_service, "fetch_role", lambda _role_id: {"title": "Engineer"}
    )
    monkeypatch.setattr(applications, "_fetch_profile", lambda _user_id: None)
    monkeypatch.setattr(
        quiz_service,
        "_build_or_load_assessment_package",
        lambda *_a, **_k: (_ for _ in ()).throw(
            CodeExecutionDisabled("sandbox unavailable for test")
        ),
    )

    quiz_service._process_pregeneration("app-1", {"title": "Engineer"})

    round_writes = [
        payload
        for table, action, payload in client.writes
        if table == "application_rounds" and action == "upsert"
    ]
    assert round_writes
    assert round_writes[-1]["details"]["generation_status"] == "runner_unavailable"
    assert all(table != "applications" for table, _action, _payload in client.writes)

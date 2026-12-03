"""Round 2 contract tests for signature inference, strict dispatch and diversity.

These cover the failure modes that made Round 2 coding questions repeat and
score the wrong package:

1. Bank problems have no ``signature``; it must be inferred from their starter
   code so the runner calls the real function (and the real C harness works).
2. A candidate must not pass by defining an unrelated callable named
   ``solution`` when the served problem declared another function.
3. The five-type contract rejects float/nested types before they reach the
   starter generators.
4. Coding generation receives prior stems and retries a rejected problem with
   the validator's reason before falling back to the fixed bank.
"""

from __future__ import annotations

import copy
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from backend.services import applications, quiz_generator, quiz_service
from backend.services.code_runner import execute_code_submission
from backend.services.quiz_generator import (
    _generate_coding_call,
    _select_medium_pattern,
    generate_dynamic_assessment_parallel,
    infer_coding_signature,
    validate_coding_problem,
)
from backend.services.quiz_service import (
    _archive_active_package,
    _build_role_coding_problems,
    _resolve_package_snapshot,
)


def _cloud_bank_problem():
    return _build_role_coding_problems("Cloud & DevOps")[0]


def test_infer_signature_from_bank_python_starter():
    problem = _cloud_bank_problem()
    assert "signature" not in problem

    signature = infer_coding_signature(problem)

    assert signature["function_name"] == "solution"
    assert [p["name"] for p in signature["parameters"]] == ["logs", "threshold_ms"]
    assert [p["type"] for p in signature["parameters"]] == ["list[str]", "int"]
    assert signature["return_type"] == "list[str]"


def test_infer_signature_from_test_cases_when_starter_missing():
    problem = {
        "test_cases": [
            {"input": [["a", "b"], 2], "expected": ["a"]},
            {"input": [[], 0], "expected": []},
        ]
    }

    signature = infer_coding_signature(problem)

    assert signature["function_name"] == "solution"
    assert [p["type"] for p in signature["parameters"]] == ["list[str]", "int"]
    assert signature["return_type"] == "list[str]"


@pytest.mark.usefixtures("require_sandbox")
def test_bank_problem_runs_through_real_c_harness():
    problem = _cloud_bank_problem()
    signature = infer_coding_signature(problem)
    cases = problem["test_cases"] + problem["hidden_test_cases"]
    code = r"""
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int compare_ips(const void* a, const void* b) {
    return strcmp(*(char**)a, *(char**)b);
}

char** solution(char** logs, int logsSize, int threshold_ms, int* returnSize) {
    char** out = malloc(sizeof(char*) * (logsSize ? logsSize : 1));
    int count = 0;
    for (int i = 0; i < logsSize; i++) {
        char ip[64];
        int status = 0;
        int latency = 0;
        sscanf(logs[i], "%63s %d %d", ip, &status, &latency);
        if (status < 500 && latency <= threshold_ms) continue;
        int duplicate = 0;
        for (int j = 0; j < count; j++) {
            if (strcmp(out[j], ip) == 0) {
                duplicate = 1;
                break;
            }
        }
        if (duplicate) continue;
        out[count] = malloc(strlen(ip) + 1);
        strcpy(out[count], ip);
        count++;
    }
    qsort(out, count, sizeof(char*), compare_ips);
    *returnSize = count;
    return out;
}
"""

    result = execute_code_submission("c", code, cases, signature=signature)

    assert result["all_passed"] is True, result["results"]


@pytest.mark.usefixtures("require_sandbox")
@pytest.mark.parametrize("language", ["python", "javascript"])
def test_declared_function_name_is_required(language):
    signature = {
        "function_name": "sumArray",
        "parameters": [{"name": "nums", "type": "list[int]"}],
        "return_type": "int",
    }
    cases = [{"id": 1, "input": [[1, 2, 3]], "expected": 6}]
    code = (
        "def solution(nums):\n    return sum(nums)\n"
        if language == "python"
        else "function solution(nums) { return nums.reduce((a, b) => a + b, 0); }\n"
    )

    result = execute_code_submission(language, code, cases, signature=signature)

    assert result["passed_count"] == 0
    assert "sumArray" in (result["results"][0].get("error") or "")


def test_float_parameter_is_rejected_before_starter_generation():
    problem = {
        "id": "code_1",
        "title": "Average",
        "signature": {
            "function_name": "average",
            "parameters": [{"name": "values", "type": "list[float]"}],
            "return_type": "int",
        },
        "reference_solution": "def average(values):\n    return int(sum(values) / len(values))\n",
        "base_test_cases": [],
    }

    is_valid, reason, assembled = validate_coding_problem(problem)

    assert is_valid is False
    assert "Unsupported signature type" in reason
    assert assembled == {}


def test_coding_prompt_contains_prior_stems_and_retry_feedback():
    captured: dict[str, str] = {}

    class _Result:
        model_used = "test-model"
        latency_ms = 1

        def to_dict(self):
            return {"problems": []}

    def fake_call_llm(**kwargs):
        captured["prompt"] = kwargs["prompt"]
        return _Result()

    with patch.object(quiz_generator, "call_llm", side_effect=fake_call_llm):
        _generate_coding_call(
            "Cloud Engineer",
            "Runs cloud infrastructure.",
            ["AWS"],
            {"coding_theme": "Cloud", "coding_hints": {}},
            "app-1",
            ["test-model"],
            "key",
            variation_seed="seed-one",
            prior_questions=["[coding/Logs] Server Access Log Latency & Anomaly Filter"],
            retry_feedback="Slot code_1: reference solution returned the wrong value",
        )

    prompt = captured["prompt"]
    assert "Server Access Log Latency & Anomaly Filter" in prompt
    assert "reference solution returned the wrong value" in prompt
    assert "seed-one" in prompt
    assert "REQUIRED PATTERN:" in prompt


def test_medium_pattern_rotates_and_excludes_prior_intervals():
    seen = {
        _select_medium_pattern([], f"assessment-seed-{index}")[0]
        for index in range(20)
    }
    assert len(seen) >= 3

    pattern, excluded = _select_medium_pattern(
        [
            "[coding/Logs] Merge overlapping maintenance windows from parallel "
            "start/end arrays"
        ],
        "assessment-seed-1",
    )

    assert "intervals" in excluded
    assert pattern != "intervals"


def _mcq(index: int) -> dict:
    return {
        "id": f"q_{index}",
        "question": f"Question {index}?",
        "topic": f"Topic{index}",
        "difficulty": "easy" if index <= 10 else ("medium" if index <= 15 else "hard"),
        "points": 3 if index <= 10 else 5,
        "options": [f"A{index}", f"B{index}", f"C{index}", f"D{index}"],
        "correct_index": index % 4,
        "explanation": (
            f"Option {index % 4} is the documented answer for question {index}; "
            "the other options describe unrelated behaviour."
        ),
    }


def _accepts_blind(mcqs, *args, **kwargs):
    return {str(q["id"]): int(q["correct_index"]) for q in mcqs}


def _accepts_review(mcqs, *args, **kwargs):
    return {
        str(q["id"]): {
            "verdict": "accept",
            "issue_type": "none",
            "difficulty_vote": q.get("difficulty"),
            "minimum_experience_years": 1,
            "confidence": 0.9,
            "reason": "",
        }
        for q in mcqs
    }


def test_rejected_coding_problem_is_retried_before_bank_fallback():
    calls: list[dict] = []

    initial = [
        {"id": "code_1", "title": "Good Problem", "signature": {"function_name": "good"}},
        {"id": "code_2", "title": "Bad Problem", "signature": {"function_name": "bad"}},
    ]
    retried = [{"id": "code_2", "title": "Retry Problem", "signature": {"function_name": "retry"}}]

    def fake_generate_coding(*args, **kwargs):
        calls.append(kwargs)
        return initial if len(calls) == 1 else retried

    def fake_validate(problem, timeout=3.0):
        title = problem.get("title")
        if title == "Bad Problem":
            return False, "reference solution returned the wrong value", {}
        return True, "Validated", dict(
            problem,
            starter_code={"python": "pass"},
            test_cases=[{"id": 1, "input": [1], "expected": 1}],
            hidden_test_cases=[],
        )

    bank_coding = [
        {"id": "code_1", "title": "Bank One", "signature": {"function_name": "bankOne"}},
        {"id": "code_2", "title": "Bank Two", "signature": {"function_name": "bankTwo"}},
    ]

    with (
        patch.object(
            quiz_generator,
            "get_settings",
            return_value=SimpleNamespace(
                gemini_api_key="key",
                gemini_model_list=["test-model"],
            ),
        ),
        patch.object(quiz_generator, "_generate_mcqs_call", return_value=None),
        patch.object(quiz_generator, "_validate_mcqs_call", side_effect=_accepts_blind),
        patch.object(quiz_generator, "_review_mcqs_call", side_effect=_accepts_review),
        patch.object(quiz_generator, "_generate_coding_call", side_effect=fake_generate_coding),
        patch.object(quiz_generator, "validate_coding_problem", side_effect=fake_validate),
        patch.object(
            quiz_generator,
            "validate_assessment_structure",
            return_value=(True, []),
        ),
    ):
        mcqs, coding, audit = generate_dynamic_assessment_parallel(
            "Cloud Engineer",
            "Runs cloud infrastructure.",
            ["AWS"],
            "app-1",
            {"domain_counts": {"cloud": 15}, "core_cs": ["os", "net", "db"]},
            fallback_mcq_provider=lambda *args, **kwargs: ([_mcq(i) for i in range(1, 19)], bank_coding),
            fallback_coding_provider=None,
            prior_question_stems=[
                "[coding/Logs] Server Access Log Latency & Anomaly Filter",
                "[mcq/Docker] Explain ENTRYPOINT",
            ],
        )

    assert len(calls) == 2
    assert any(
        "Server Access Log Latency & Anomaly Filter" in stem
        for stem in calls[0]["prior_questions"]
    )
    assert "Good Problem" in calls[1]["prior_questions"]
    assert "reference solution returned the wrong value" in calls[1]["retry_feedback"]

    assert [problem["title"] for problem in coding] == ["Good Problem", "Retry Problem"]
    assert audit["llm_coding_count"] == 2
    assert audit["bank_coding_count"] == 0
    assert len(mcqs) == 18


def test_package_snapshot_scores_the_package_the_candidate_saw():
    active_questions = [{"id": "q_1", "type": "mcq", "description": "Active"}]
    active_solutions = {"q_1": {"type": "mcq", "correct_index": 0}}
    historical_questions = [{"id": "q_1", "type": "mcq", "description": "Historical"}]
    historical_solutions = {"q_1": {"type": "mcq", "correct_index": 1}}
    details = {
        "package_id": "pkg-active",
        "questions": active_questions,
        "solutions": active_solutions,
        "package_history": [
            {
                "package_id": "pkg-old",
                "questions": historical_questions,
                "solutions": historical_solutions,
                "generated_at": "2026-01-01T00:00:00Z",
            }
        ],
    }

    pkg, resolved, from_history = _resolve_package_snapshot(
        {"id": "app-1"}, {}, {"details": details}, details, "pkg-old"
    )

    assert from_history is True
    assert pkg["questions"] == historical_questions
    assert pkg["solutions"] == historical_solutions
    assert resolved is details

    active_pkg, _, active_from_history = _resolve_package_snapshot(
        {"id": "app-1"}, {}, {"details": details}, details, "pkg-active"
    )

    assert active_from_history is False
    assert active_pkg["questions"] == active_questions

    with pytest.raises(HTTPException) as excinfo:
        _resolve_package_snapshot(
            {"id": "app-1"}, {}, {"details": details}, details, "pkg-unknown"
        )
    assert excinfo.value.status_code == 409


def test_archive_active_package_keeps_a_scorable_snapshot():
    details = {
        "package_id": "pkg-live",
        "generated_at": "2026-02-02T00:00:00Z",
        "source": "gemini_dynamic",
        "questions": [{"id": "q_1"}],
        "solutions": {"q_1": {"type": "mcq"}},
    }

    archived = _archive_active_package(dict(details))

    assert archived["package_id"] == "pkg-live"
    assert archived["package_history"][0]["package_id"] == "pkg-live"
    assert archived["package_history"][0]["solutions"] == {"q_1": {"type": "mcq"}}


class _MemoryRoundQuery:
    def __init__(self, client: "_MemoryRoundClient", table_name: str):
        self.client = client
        self.table_name = table_name
        self.payload = None

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, *_args, **_kwargs):
        return self

    def upsert(self, payload, **_kwargs):
        self.payload = payload
        return self

    def execute(self):
        with self.client.lock:
            if self.payload is not None:
                self.client.row = copy.deepcopy(self.payload)
                self.payload = None
                return SimpleNamespace(data=[])
            if self.table_name == "application_rounds" and self.client.row is not None:
                return SimpleNamespace(data=[copy.deepcopy(self.client.row)])
            return SimpleNamespace(data=[])


class _MemoryRoundClient:
    """Minimal in-memory stand-in for the application_rounds table."""

    def __init__(self, row: dict | None = None):
        self.row = copy.deepcopy(row)
        self.lock = threading.RLock()

    def table(self, name: str):
        return _MemoryRoundQuery(self, name)


def _coding(index: int) -> dict:
    return {
        "id": f"code_{index}",
        "type": "coding",
        "title": f"Coding {index}",
        "difficulty": "easy" if index == 1 else "medium",
        "description": f"Solve coding problem {index}",
        "topic": "Coding",
        "constraints": [],
        "examples": [],
        "starter_code": {"python": "def solve():\n    return 0\n"},
        "signature": {
            "function_name": "solve",
            "parameters": [],
            "return_type": "int",
        },
        "test_cases": [{"id": 1, "input": [], "expected": 0}],
        "hidden_test_cases": [],
    }


def _dynamic_package():
    audit = {
        "source": "gemini_dynamic",
        "llm_mcq_count": 18,
        "bank_mcq_count": 0,
        "llm_coding_count": 2,
        "bank_coding_count": 0,
        "model_used": "test-model",
        "prompt_version": "r2-v4",
        "seed": "test-seed",
        "prior_question_count": 0,
        "fallback_records": [],
        # Every served MCQ must trace to an accepted gate record.
        "mcq_quality_gate": {
            "questions": [
                {
                    "pass": "initial",
                    "slot": f"q_{index}",
                    "tier": _mcq(index)["difficulty"],
                    "accepted": True,
                }
                for index in range(1, 19)
            ]
        },
    }
    return [_mcq(i) for i in range(1, 19)], [_coding(1), _coding(2)], audit


def test_concurrent_package_builds_return_one_stable_package(monkeypatch):
    client = _MemoryRoundClient()
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: client)
    # Generation is mocked in this test; only the package lock is under test.
    monkeypatch.setattr(quiz_service, "ensure_code_execution_available", lambda: None)

    generation_calls: list[dict] = []

    def fake_dynamic(**kwargs):
        generation_calls.append(kwargs)
        # Widen the window where a second request could otherwise start its own
        # generation before the first package is stored.
        time.sleep(0.1)
        return _dynamic_package()

    monkeypatch.setattr(
        quiz_service, "_generate_dynamic_questions_via_gemini", fake_dynamic
    )

    barrier = threading.Barrier(2)
    packages: list[dict] = []
    errors: list[BaseException] = []

    def build():
        try:
            barrier.wait(timeout=5)
            packages.append(
                quiz_service._build_or_load_assessment_package(
                    {"id": "app-1", "candidate_name": "Ada"},
                    {"title": "Engineer"},
                )
            )
        except BaseException as exc:  # pragma: no cover - surfaced via assert
            errors.append(exc)

    threads = [threading.Thread(target=build) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert not errors
    assert len(generation_calls) == 1
    assert len(packages) == 2
    package_ids = {pkg["round"]["details"]["package_id"] for pkg in packages}
    assert len(package_ids) == 1
    assert packages[0]["questions"] == packages[1]["questions"]


def test_queue_worker_does_not_replace_a_ready_llm_package(monkeypatch):
    client = _MemoryRoundClient(
        {
            "round_status": "Pending",
            "details": {
                "questions": [{"id": "q_1"}],
                "solutions": {"q_1": {"type": "mcq", "correct_index": 0}},
                "generation_status": "ready",
                "source": "gemini_dynamic",
                "llm_mcq_count": 18,
            },
        }
    )
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: client)

    def fail_build(*_args, **_kwargs):
        raise AssertionError("queue worker rebuilt a ready package")

    monkeypatch.setattr(
        quiz_service, "_build_or_load_assessment_package", fail_build
    )

    quiz_service._process_pregeneration("app-1", {"title": "Engineer"})

    assert client.row["details"]["generation_status"] == "ready"


class _LifecycleQuery:
    def __init__(self, client: "_LifecycleSupabase", table_name: str):
        self.client = client
        self.table_name = table_name
        self.action = None
        self.payload = None
        self.filters: list[tuple[str, object]] = []

    def select(self, *_args, **_kwargs):
        self.action = "select"
        return self

    def insert(self, payload):
        self.action = "insert"
        self.payload = copy.deepcopy(payload)
        return self

    def update(self, payload):
        self.action = "update"
        self.payload = copy.deepcopy(payload)
        return self

    def upsert(self, payload, **_kwargs):
        self.action = "upsert"
        self.payload = copy.deepcopy(payload)
        return self

    def eq(self, key, value):
        self.filters.append((key, value))
        return self

    def limit(self, _count):
        return self

    def _matches(self, row: dict) -> bool:
        return all(row.get(key) == value for key, value in self.filters)

    def execute(self):
        with self.client.lock:
            rows = self.client.tables.setdefault(self.table_name, [])
            if self.action == "select":
                return SimpleNamespace(
                    data=[
                        copy.deepcopy(row)
                        for row in rows
                        if self._matches(row)
                    ]
                )
            if self.action == "insert":
                rows.append(copy.deepcopy(self.payload))
                return SimpleNamespace(data=[copy.deepcopy(self.payload)])
            if self.action == "update":
                updated = []
                for row in rows:
                    if self._matches(row):
                        row.update(copy.deepcopy(self.payload))
                        updated.append(copy.deepcopy(row))
                return SimpleNamespace(data=updated)
            if self.action == "upsert":
                payload = copy.deepcopy(self.payload)
                conflict = ("application_id", "round_number")
                existing = next(
                    (
                        row
                        for row in rows
                        if all(
                            row.get(key) == payload.get(key)
                            for key in conflict
                            if key in payload
                        )
                    ),
                    None,
                )
                if existing is not None:
                    existing.clear()
                    existing.update(payload)
                    return SimpleNamespace(data=[copy.deepcopy(existing)])
                rows.append(payload)
                return SimpleNamespace(data=[copy.deepcopy(payload)])
            return SimpleNamespace(data=[])


class _LifecycleSupabase:
    """In-memory tables used by the Round 2 reconduct lifecycle test."""

    def __init__(self, rows: dict[str, list[dict]] | None = None):
        self.tables = copy.deepcopy(rows or {})
        self.lock = threading.RLock()

    def table(self, name: str):
        return _LifecycleQuery(self, name)


@pytest.mark.usefixtures("require_sandbox")
def test_round2_reconduct_lifecycle_scores_the_served_package(monkeypatch):
    old_questions = [
        {
            "index": 1,
            "id": "old_q",
            "type": "mcq",
            "difficulty": "easy",
            "points": 3,
            "options": ["A", "B"],
            "description": "Old package question",
        }
    ]
    old_solutions = {
        "old_q": {"type": "mcq", "correct_index": 0, "points": 3}
    }
    old_row = {
        "application_id": "app-1",
        "round_number": 2,
        "round_type": "Technical Quiz",
        "round_status": "Failed",
        "score": 12.0,
        "started_at": "2026-01-01T10:00:00+00:00",
        "completed_at": "2026-01-01T10:30:00+00:00",
        "details": {
            "package_id": "old-pkg",
            "generated_at": "2026-01-01T09:00:00+00:00",
            "questions": old_questions,
            "solutions": old_solutions,
            "generation_status": "ready",
            "source": "gemini_dynamic",
            "llm_mcq_count": 18,
            "session_locked": True,
            "completed_at": "2026-01-01T10:30:00+00:00",
            "score": 12.0,
            "package_history": [
                {
                    "package_id": "older-pkg",
                    "generated_at": "2025-12-01T09:00:00+00:00",
                    "questions": [{"id": "older_q"}],
                    "solutions": {"older_q": {"type": "mcq"}},
                    "source": "gemini_dynamic",
                }
            ],
        },
    }
    application = {
        "id": "app-1",
        "candidate_id": "cand-1",
        "job_role_id": "role-1",
        "decision_status": "Shortlisted",
        "overall_score": 90.0,
    }
    client = _LifecycleSupabase(
        {
            "application_rounds": [old_row],
            "applications": [dict(application)],
            "application_events": [],
        }
    )
    role = {"title": "Cloud Engineer", "slug": "cloud", "skills_required": ["AWS"]}

    monkeypatch.setattr(quiz_service, "get_supabase", lambda: client)
    monkeypatch.setattr(applications, "get_supabase", lambda: client)
    monkeypatch.setattr(applications, "fetch_application", lambda _id: dict(application))
    monkeypatch.setattr(quiz_service, "fetch_application", lambda _id: dict(application))
    monkeypatch.setattr(quiz_service, "fetch_role", lambda _id: dict(role))
    monkeypatch.setattr(applications, "_fetch_profile", lambda _id: None)
    monkeypatch.setattr(
        quiz_service, "enqueue_assessment_generation", lambda *_a, **_k: True
    )
    monkeypatch.setattr(
        quiz_service, "invalidate_application_list_cache", lambda: None
    )
    monkeypatch.setattr(
        quiz_service,
        "get_settings",
        lambda: SimpleNamespace(code_execution_enabled=True),
    )

    generation_calls: list[dict] = []

    def fake_dynamic(**kwargs):
        generation_calls.append(kwargs)
        return _dynamic_package()

    monkeypatch.setattr(
        quiz_service, "_generate_dynamic_questions_via_gemini", fake_dynamic
    )

    # 1. Recruiter reconduct clears the old package but keeps it for audit.
    applications.reconduct_application_round(
        "app-1", 2, "Candidate reported a broken package", {"email": "r@x.com"}
    )
    reset_details = client.tables["application_rounds"][0]["details"]
    assert "questions" not in reset_details
    assert "solutions" not in reset_details
    assert reset_details["generation_status"] == "queued"
    assert reset_details["previous_packages"][0]["package_id"] == "old-pkg"
    assert {
        entry["package_id"] for entry in reset_details["previous_packages"]
    } == {"old-pkg", "older-pkg"}
    assert all(
        "solutions" not in entry
        for entry in reset_details["previous_packages"]
    )

    # 2. The background worker generates and stores the replacement package.
    quiz_service._process_pregeneration("app-1", dict(role))
    ready_details = client.tables["application_rounds"][0]["details"]
    assert ready_details["generation_status"] == "ready"
    assert len(generation_calls) == 1

    # 3. GET serves exactly one package and start locks onto it.
    quiz = quiz_service.get_quiz_for_application("app-1", {"user_id": "cand-1"})
    served_package_id = quiz["package_id"]
    assert quiz["is_ready"] is True
    assert served_package_id not in {"", "old-pkg", "older-pkg"}

    started = quiz_service.start_quiz_for_application(
        "app-1", {"user_id": "cand-1"}
    )
    assert started["package_id"] == served_package_id
    assert len(generation_calls) == 1

    # A package from the previous attempt is not submittable after reconduct.
    with pytest.raises(HTTPException) as excinfo:
        quiz_service.submit_quiz_for_application(
            "app-1",
            {"user_id": "cand-1"},
            {"mcq": {}, "coding": {}},
            package_id="old-pkg",
        )
    assert excinfo.value.status_code == 409

    # 4. Submit against the package the candidate actually loaded.
    answers = {
        "mcq": {
            q["id"]: int(q["id"].split("_")[1]) % 4
            for q in quiz["questions"]
            if q["type"] == "mcq"
        },
        "coding": {},
    }
    result = quiz_service.submit_quiz_for_application(
        "app-1", {"user_id": "cand-1"}, answers, package_id=served_package_id
    )

    assert result["score"] == 70.0
    submitted = client.tables["application_rounds"][0]["details"]
    assert submitted["submitted_package_id"] == served_package_id
    assert submitted["scored_package_id"] == served_package_id
    assert submitted["package_id"] == served_package_id
    assert submitted["scored_from_history"] is False
    assert submitted["questions"] == ready_details["questions"]


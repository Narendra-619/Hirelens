"""Regression tests for coding partial credit on Round 2.

The served ``code_2`` problem accepted an empty list as the correct answer when
no pair matched. A candidate submitted the JavaScript starter unchanged
(``return []``), passed the three empty-result cases, and earned 6.75/18 even
though the code never implemented the task.

Partial credit must require at least one positive (non-default) test case to
pass. Empty/default cases still run and still count for a correct solution, but
a submission that only satisfies them earns zero for that problem.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from backend.services import applications, quiz_service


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


def _package():
    started_at = datetime.now(timezone.utc).isoformat()
    expires_at = (
        datetime.now(timezone.utc) + timedelta(minutes=quiz_service.TIME_LIMIT_MINUTES)
    ).isoformat()
    details = {
        "assessment_started_at": started_at,
        "assessment_expires_at": expires_at,
        "package_id": "pkg-coding-credit",
        "questions": [
            {
                "id": "code_1",
                "type": "coding",
                "title": "Optimal Pair",
                "difficulty": "medium",
                "points": 18,
                "index": 1,
            }
        ],
        "solutions": {
            "code_1": {
                "type": "coding",
                "test_cases": [
                    {"id": 1, "input": [[10, 20, 30, 40], 55], "expected": [10, 40]},
                    {"id": 2, "input": [[50, 60, 70], 40], "expected": []},
                    {"id": 3, "input": [[15, 25, 35, 45], 60], "expected": [15, 45]},
                ],
                "hidden_test_cases": [
                    {"id": 101, "input": [[], 55], "expected": []},
                    {"id": 102, "input": [[50], 40], "expected": []},
                    {"id": 103, "input": [[15, 15, 15], 60], "expected": [15, 15]},
                    {"id": 104, "input": [[5, 45, 10, 40], 50], "expected": [5, 45]},
                    {"id": 105, "input": [[40, 30, 20, 10], 55], "expected": [10, 40]},
                ],
                "points": 18,
                "signature": {
                    "function_name": "find_optimal_service_pair",
                    "parameters": [
                        {"name": "requests", "type": "list[int]"},
                        {"name": "target_capacity", "type": "int"},
                    ],
                    "return_type": "list[int]",
                    "order_matters": True,
                },
            }
        },
        "round_status": "In Progress",
        "completed_at": None,
    }
    return {
        "questions": details["questions"],
        "solutions": details["solutions"],
        "round": {"details": details, "round_status": "In Progress"},
    }


def _submit_with_passed_indices(monkeypatch, passed_indices):
    client = _FakeSupabase()
    package = _package()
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
    monkeypatch.setattr(quiz_service, "fetch_role", lambda role_id: {"title": "Engineer"})
    monkeypatch.setattr(
        quiz_service, "_build_or_load_assessment_package", lambda application, role: package
    )
    monkeypatch.setattr(quiz_service, "ensure_code_execution_available", lambda: None)
    monkeypatch.setattr(applications, "_fetch_profile", lambda user_id: None)

    def fake_execute(language, code, cases, signature=None):
        results = [
            {"id": case.get("id"), "passed": index in passed_indices}
            for index, case in enumerate(cases)
        ]
        passed = sum(1 for item in results if item["passed"])
        return {
            "language": language,
            "passed_count": passed,
            "total_count": len(cases),
            "all_passed": bool(cases) and passed == len(cases),
            "results": results,
        }

    monkeypatch.setattr(quiz_service, "execute_code_submission", fake_execute)
    monkeypatch.setattr(quiz_service, "invalidate_application_list_cache", lambda: None)

    return quiz_service.submit_quiz_for_application(
        application_id="app-1",
        candidate_user={"user_id": "cand-1"},
        answers={
            "coding": {
                "code_1": {
                    "code": "function find_optimal_service_pair(requests, target) { return []; }",
                    "language": "javascript",
                }
            }
        },
        proctoring_log={"tab_switches": 0},
    )


def test_empty_only_coding_passes_earn_zero_partial_credit(monkeypatch):
    # Indices 1, 3 and 4 are the three empty-list cases in the served package.
    result = _submit_with_passed_indices(monkeypatch, passed_indices={1, 3, 4})

    coding = next(item for item in result["details"]["breakdown"] if item["type"] == "coding")
    assert coding["tests_passed"] == 3
    assert coding["positive_tests"] == 5
    assert coding["positive_passed"] == 0
    assert coding["points_earned"] == 0.0
    assert coding["credit_suppressed"] is True
    assert coding["is_correct"] is False


def test_a_positive_test_unlocks_partial_credit(monkeypatch):
    # One positive case plus the three empty cases: 4/8 tests, but the positive
    # pass proves the submission implements part of the task.
    result = _submit_with_passed_indices(monkeypatch, passed_indices={0, 1, 3, 4})

    coding = next(item for item in result["details"]["breakdown"] if item["type"] == "coding")
    assert coding["tests_passed"] == 4
    assert coding["positive_passed"] == 1
    assert coding["points_earned"] == 9.0
    assert coding["credit_suppressed"] is False


def test_all_tests_passing_still_earns_full_credit(monkeypatch):
    result = _submit_with_passed_indices(monkeypatch, passed_indices=set(range(8)))

    coding = next(item for item in result["details"]["breakdown"] if item["type"] == "coding")
    assert coding["tests_passed"] == 8
    assert coding["positive_passed"] == 5
    assert coding["points_earned"] == 18.0
    assert coding["is_correct"] is True

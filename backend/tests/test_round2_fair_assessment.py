"""Regression tests for the Round 2 fair-assessment fixes (audit R1, R2, R9, N1).

These pin four defects that let a candidate be scored against a package the
quality gate never approved:

1. R1: medium bank items were relabelled as "hard" in two places, so the hard
   tier (45% of the MCQ section) was populated by questions the reviewer would
   never have accepted as hard.
2. R2: bank items skipped ``_evaluate_mcq_gate`` entirely, so a served package
   could contain questions with no blind-answer or content-review evidence.
3. R9: the rewrite schema accepted an object with only ``correct_index`` and
   ``explanation``, consuming a rejected slot without a usable question.
4. N1: ``submit`` did not require the assessment to have been started, so a
   candidate could be scored on a package without ever beginning the clock.

The chosen policy is fail-closed: if a genuinely approved question cannot be
produced for every slot, generation raises a clear retryable error instead of
serving an unapproved bank package.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from backend.prompts.schemas import McqQuestionItem
from backend.services import applications, quiz_generator, quiz_service
from backend.services.quiz_generator import generate_dynamic_assessment_parallel

# The named exception is introduced by this phase. Using getattr keeps the
# pre-fix test run importable so every failure is reported, not just a
# collection error.
AssessmentGenerationError = getattr(
    quiz_generator, "AssessmentGenerationError", RuntimeError
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _mcq(
    index: int,
    difficulty: str | None = None,
    question: str | None = None,
    options: list[str] | None = None,
    correct_index: int = 0,
    explanation: str | None = None,
) -> dict:
    tier = difficulty or ("easy" if index <= 10 else ("medium" if index <= 15 else "hard"))
    return {
        "id": f"q_{index}",
        "question": question or f"Which documented command handles task {index}?",
        "options": options
        or [
            f"documented-command-{index}",
            f"invalid-command-{index}",
            f"unrelated-command-{index}",
            f"deprecated-command-{index}",
        ],
        "correct_index": correct_index,
        "topic": f"Topic{index}",
        "difficulty": tier,
        "points": 3 if tier == "easy" else 5,
        "explanation": explanation
        or f"Option {correct_index} is correct; the other options are documented but do not perform task {index}.",
    }


def _settings() -> SimpleNamespace:
    return SimpleNamespace(
        gemini_api_key="test-key",
        gemini_model_list=["test-model"],
        gemini_review_model_list=["review-model"],
    )


def _blind_answers(mcqs, *args, **kwargs):
    return {str(q.get("id")): int(q.get("correct_index")) for q in mcqs}


def _review_accepts(mcqs, **kwargs):
    return {
        str(q.get("id")): {
            "verdict": "accept",
            "issue_type": "none",
            "difficulty_vote": q.get("difficulty"),
            "minimum_experience_years": 1,
            "confidence": 0.9,
            "reason": "",
        }
        for q in mcqs
    }


def _bank_mcqs(*, easy: int = 10, medium: int = 8, hard: int = 0) -> list[dict]:
    bank: list[dict] = []
    index = 1
    for tier, count in (("easy", easy), ("medium", medium), ("hard", hard)):
        for _ in range(count):
            bank.append(
                {
                    "id": f"bank_{index}",
                    "question": f"Bank question {index}?",
                    "options": [
                        f"bank-{index}-a",
                        f"bank-{index}-b",
                        f"bank-{index}-c",
                        f"bank-{index}-d",
                    ],
                    "correct_index": 0,
                    "topic": f"BankTopic{index}",
                    "difficulty": tier,
                    "points": 3 if tier == "easy" else 5,
                    "explanation": "Bank questions are pre-reviewed.",
                }
            )
            index += 1
    return bank


def _valid_coding(problem):
    assembled = dict(problem)
    assembled.setdefault("id", "code_1")
    assembled["difficulty"] = "easy" if assembled["id"] == "code_1" else "medium"
    assembled["points"] = 12 if assembled["id"] == "code_1" else 18
    assembled.setdefault("title", "Coding")
    assembled["starter_code"] = {}
    return True, "Validated", assembled


def _coding() -> list[dict]:
    return [
        {"id": "code_1", "title": "One"},
        {"id": "code_2", "title": "Two"},
    ]


# ---------------------------------------------------------------------------
# R1: the static bank has no genuine hard items
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "role_title",
    [
        "Cloud DevOps Engineer",
        "Data Scientist",
        "AI / ML Engineer",
        "Cybersecurity Engineer",
        "Full Stack Developer",
    ],
)
def test_bank_never_promotes_medium_to_hard(role_title):
    """Static bank provides genuine Hard items and never promotes Medium items."""
    mcqs, _coding_problems = quiz_service._get_fallback_questions(
        None, role_title, candidate_seed="app-r1"
    )

    assert len(mcqs) == 18
    assert sum(1 for q in mcqs if q["difficulty"] == "easy") == 10
    assert sum(1 for q in mcqs if q["difficulty"] == "medium") == 5
    hard_items = [q for q in mcqs if q["difficulty"] == "hard"]
    assert len(hard_items) == 3
    for q in mcqs:
        assert quiz_generator.validate_mcq_quality(q, q["difficulty"]) == []

    # Attempting to place a medium bank item into a hard slot must still reject.
    accepted, rejections = quiz_generator._evaluate_preaudited_bank_candidates(
        [{"id": "q_16", "difficulty": "medium", "question": "A synthetic sample medium item.", "options": ["A", "B", "C", "D"], "correct_index": 0, "explanation": "Option A explains why this rule applies clearly."}],
        {"q_16": "hard"},
    )
    assert accepted == []
    assert rejections and "does not match slot tier 'hard'" in rejections[0]["issues"][0]


class _RoundClient:
    """Minimal in-memory application_rounds client for package/status tests."""

    def __init__(self, row: dict | None = None):
        self.row = row
        self.writes: list[tuple[str, str, dict]] = []

    def table(self, name: str):
        return _RoundQuery(self, name)


class _RoundQuery:
    def __init__(self, client: _RoundClient, table_name: str):
        self.client = client
        self.table_name = table_name
        self.action = "select"
        self.payload = None

    def select(self, *_args, **_kwargs):
        self.action = "select"
        return self

    def eq(self, *_args, **_kwargs):
        return self

    def update(self, payload):
        self.action = "update"
        self.payload = payload
        return self

    def insert(self, payload):
        self.action = "insert"
        self.payload = payload
        return self

    def upsert(self, payload, **_kwargs):
        self.action = "upsert"
        self.payload = payload
        return self

    def execute(self):
        if self.action == "select":
            rows = [self.client.row] if self.client.row else []
            return SimpleNamespace(data=list(rows))
        self.client.writes.append((self.table_name, self.action, self.payload))
        if self.action == "upsert":
            self.client.row = self.payload
        return SimpleNamespace(data=[])


def test_package_build_never_promotes_medium_to_hard(monkeypatch):
    client = _RoundClient()
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: client)
    monkeypatch.setattr(quiz_service, "ensure_code_execution_available", lambda: None)

    mcqs = [_mcq(index) for index in range(1, 19)]
    for index, question in enumerate(mcqs[:10], start=1):
        question["difficulty"] = "easy"
        question["points"] = 3
    for question in mcqs[10:18]:
        question["difficulty"] = "medium"
        question["points"] = 5

    audit = {
        "source": "gemini_dynamic",
        "llm_mcq_count": 18,
        "bank_mcq_count": 0,
        "llm_coding_count": 2,
        "bank_coding_count": 0,
        "model_used": "test-model",
        "fallback_records": [],
        "mcq_quality_gate": {"questions": []},
    }
    monkeypatch.setattr(
        quiz_service,
        "_generate_dynamic_questions_via_gemini",
        lambda **_kwargs: (mcqs, _coding(), audit),
    )

    with pytest.raises(AssessmentGenerationError, match="(?i)retry"):
        quiz_service._build_or_load_assessment_package(
            {"id": "app-r1", "candidate_name": "Ada"},
            {"title": "Cloud DevOps Engineer"},
        )

    stored = [
        payload
        for _table, action, payload in client.writes
        if action == "upsert" and payload.get("details", {}).get("questions")
    ]
    assert stored == []
    for question in mcqs:
        assert question["difficulty"] != "hard"


def test_package_build_rejects_a_question_without_gate_evidence(monkeypatch):
    client = _RoundClient()
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: client)
    monkeypatch.setattr(quiz_service, "ensure_code_execution_available", lambda: None)

    mcqs = [_mcq(index) for index in range(1, 19)]
    audit = {
        "source": "gemini_dynamic",
        "llm_mcq_count": 18,
        "bank_mcq_count": 0,
        "llm_coding_count": 2,
        "bank_coding_count": 0,
        "model_used": "test-model",
        "fallback_records": [],
        "mcq_quality_gate": {
            "questions": [
                {
                    "pass": "initial",
                    "slot": f"q_{index}",
                    "tier": mcqs[index - 1]["difficulty"],
                    "accepted": True,
                }
                for index in range(1, 18)
            ]
        },
    }
    monkeypatch.setattr(
        quiz_service,
        "_generate_dynamic_questions_via_gemini",
        lambda **_kwargs: (mcqs, _coding(), audit),
    )

    with pytest.raises(AssessmentGenerationError, match="(?i)evidence"):
        quiz_service._build_or_load_assessment_package(
            {"id": "app-evidence", "candidate_name": "Ada"},
            {"title": "Cloud DevOps Engineer"},
        )

    stored = [
        payload
        for _table, action, payload in client.writes
        if action == "upsert" and payload.get("details", {}).get("questions")
    ]
    assert stored == []


# ---------------------------------------------------------------------------
# R2: every final MCQ must carry accepted gate evidence
# ---------------------------------------------------------------------------


def _run_generation(rewrite_return, *, bank=None):
    initial = [_mcq(index) for index in range(1, 19)]
    # A hard recall question fails the deterministic gate.
    initial[15] = _mcq(
        16,
        difficulty="hard",
        question="Which command shows which process is listening on a TCP port?",
    )
    calls = {"review": 0}

    def review_side_effect(mcqs, *args, **kwargs):
        calls["review"] += 1
        return _review_accepts(mcqs)

    with (
        patch.object(quiz_generator, "get_settings", return_value=_settings()),
        patch.object(quiz_generator, "_generate_mcqs_call", return_value=initial),
        patch.object(quiz_generator, "_validate_mcqs_call", side_effect=_blind_answers),
        patch.object(quiz_generator, "_review_mcqs_call", side_effect=review_side_effect),
        patch.object(
            quiz_generator, "_regenerate_mcq_slots_call", return_value=rewrite_return
        ),
        patch.object(quiz_generator, "_generate_coding_call", return_value=_coding()),
        patch.object(quiz_generator, "validate_coding_problem", side_effect=_valid_coding),
    ):
        mcqs, final_coding, audit = generate_dynamic_assessment_parallel(
            role_title="Cloud DevOps Engineer",
            role_description="Runs cloud infrastructure.",
            skills_required=["AWS", "Kubernetes"],
            application_id="app-r2",
            blueprint={
                "domain_counts": {"cloud": 15},
                "core_cs": ["os", "net", "dsa"],
            },
            fallback_mcq_provider=lambda *args, **kwargs: (
                bank if bank is not None else _bank_mcqs(hard=1),
                [],
            ),
            fallback_coding_provider=None,
        )

    return mcqs, final_coding, audit, calls


def test_every_final_mcq_has_gate_evidence():
    mcqs, _, audit, calls = _run_generation(None)

    evidence = audit["mcq_quality_gate"]["questions"]
    accepted_slots = {
        str(record.get("slot"))
        for record in evidence
        if record.get("accepted") is True
    }

    assert len(mcqs) == 18
    assert {str(q["id"]) for q in mcqs} == accepted_slots
    assert audit["bank_mcq_count"] == 1
    assert audit["mcq_quality_gate"]["bank_fallback_count"] == 1

    bank_record = next(
        record
        for record in evidence
        if record.get("slot") == "q_16" and record.get("pass") == "bank"
    )
    assert bank_record["accepted"] is True
    assert bank_record["tier"] == "hard"
    assert bank_record["stage"] == "preaudited_bank"
    assert bank_record["preaudited_bank"] is True
    assert bank_record["blind_match"] is None
    # Bank fallback must never make an extra Gemini review pass.
    assert calls["review"] == 1


def test_full_bank_failure_returns_a_clear_retry_error():
    """A 10-easy/8-medium bank cannot satisfy the three hard slots."""

    with (
        patch.object(quiz_generator, "get_settings", return_value=_settings()),
        patch.object(quiz_generator, "_generate_mcqs_call", return_value=None),
        patch.object(quiz_generator, "_validate_mcqs_call", side_effect=_blind_answers),
        patch.object(
            quiz_generator,
            "_review_mcqs_call",
            side_effect=lambda mcqs, *a, **k: _review_accepts(mcqs),
        ),
        patch.object(quiz_generator, "_generate_coding_call", return_value=_coding()),
        patch.object(quiz_generator, "validate_coding_problem", side_effect=_valid_coding),
    ):
        with pytest.raises(RuntimeError, match="(?i)retry"):
            generate_dynamic_assessment_parallel(
                role_title="Cloud DevOps Engineer",
                role_description="Runs cloud infrastructure.",
                skills_required=["AWS", "Kubernetes"],
                application_id="app-no-hard",
                blueprint={
                    "domain_counts": {"cloud": 15},
                    "core_cs": ["os", "net", "dsa"],
                },
                fallback_mcq_provider=lambda *args, **kwargs: (_bank_mcqs(), []),
                fallback_coding_provider=None,
            )


def test_generation_failure_is_stored_as_a_retryable_status(monkeypatch):
    client = _RoundClient()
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
    monkeypatch.setattr(
        quiz_service,
        "_build_or_load_assessment_package",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssessmentGenerationError(
                "Round 2 could not produce a fully approved assessment. Retry generation."
            )
        ),
    )

    quiz_service._process_pregeneration("app-failed", {"title": "Engineer"})

    round_writes = [
        payload
        for table, action, payload in client.writes
        if table == "application_rounds" and action == "upsert"
    ]
    assert round_writes
    details = round_writes[-1]["details"]
    assert details["generation_status"] == "generation_failed"
    assert details["generation_retryable"] is True
    assert "retry" in details["generation_error"].lower()
    assert "questions" not in details
    assert all(table != "applications" for table, _action, _payload in client.writes)


def test_pregeneration_recovers_automatically_on_second_background_try(monkeypatch):
    client = _RoundClient()
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: client)
    monkeypatch.setattr(quiz_service, "PREGENERATION_RETRY_DELAY_SECONDS", 0)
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
    attempts = {"count": 0}

    def flaky_build(*_args, **_kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise AssessmentGenerationError(
                "16/18 MCQ slots passed the quality gate; retrying."
            )
        return {"generation_status": "ready", "questions": [{"id": "q_1"}]}

    monkeypatch.setattr(
        quiz_service, "_build_or_load_assessment_package", flaky_build
    )

    quiz_service._process_pregeneration("app-recover", {"title": "Engineer"})

    assert attempts["count"] == 2
    assert all(
        (payload.get("details") or {}).get("generation_status") != "generation_failed"
        for table, action, payload in client.writes
        if table == "application_rounds" and action == "upsert"
    )
    app_updates = [
        payload
        for table, action, payload in client.writes
        if table == "applications" and action == "update"
    ]
    assert app_updates and app_updates[-1]["current_stage"] == "Technical Quiz"


def test_pregeneration_sends_fresh_expires_at_in_invitation_email(monkeypatch):
    client = _RoundClient()
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: client)
    monkeypatch.setattr(quiz_service, "PREGENERATION_RETRY_DELAY_SECONDS", 0)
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
        quiz_service, "fetch_role", lambda _role_id: {"title": "Cloud DevOps Engineer"}
    )
    monkeypatch.setattr(
        quiz_service,
        "_build_or_load_assessment_package",
        lambda *_args, **_kwargs: {
            "round": {
                "details": {
                    "generation_status": "ready",
                    "expires_at": "2026-12-24T10:08:04.949422+00:00",
                }
            },
            "questions": [{"id": "q_1"}],
            "solutions": {"q_1": {"correct_index": 0}},
        },
    )
    monkeypatch.setattr(
        "backend.services.applications._fetch_profile",
        lambda _cid: {"email": "saroj@example.com", "full_name": "Saroj"},
    )
    sent = []
    monkeypatch.setattr(
        "backend.services.email_service.send_round2_invitation_email",
        lambda **kwargs: sent.append(kwargs) or True,
    )

    quiz_service._process_pregeneration("app-exp", {"title": "Cloud DevOps Engineer"})

    assert len(sent) == 1
    assert sent[0]["expires_at"] == "2026-12-24T10:08:04.949422+00:00"


def test_round2_mcq_generation_uses_extended_batch_budget(monkeypatch):
    captured: dict[str, object] = {}
    settings = SimpleNamespace(
        gemini_api_key="test-key",
        round2_llm_timeout_seconds=90.0,
        round2_mcq_generation_timeout_seconds=180.0,
        round2_max_retry_passes=3,
        round2_generation_budget_seconds=600.0,
    )
    monkeypatch.setattr(quiz_generator, "get_settings", lambda: settings)
    monkeypatch.setattr(quiz_generator, "is_round2_llm_breaker_open", lambda: False)
    monkeypatch.setattr(quiz_generator, "record_fallback", lambda *args, **kwargs: None)

    def fake_call_llm(**kwargs):
        captured.update(kwargs)
        raise RuntimeError("stop after capture")

    monkeypatch.setattr(quiz_generator, "call_llm", fake_call_llm)

    quiz_generator._generate_mcqs_call(
        role_title="Cloud DevOps Engineer",
        role_description="Build cloud infra",
        skills_required=["Docker", "Terraform"],
        subtopics={"easy_subtopics": [], "medium_subtopics": [], "hard_subtopics": []},
        application_id="app-budget",
        models=["m1", "m2", "m3"],
        api_key="test-key",
    )

    assert captured["timeout"] == 180.0
    assert captured["per_attempt_timeout"] == 45.0
    assert captured["max_retry_passes"] == 3


def test_round2_carryover_skips_full_regen_and_only_rewrites_missing_slots(monkeypatch):
    monkeypatch.setattr(quiz_generator, "is_round2_llm_breaker_open", lambda: False)
    monkeypatch.setattr(quiz_generator, "record_fallback", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        quiz_generator,
        "get_settings",
        lambda: SimpleNamespace(
            gemini_api_key="test-key",
            gemini_model_list=["lite-model"],
            gemini_review_model_list=["strong-model"],
            round2_llm_timeout_seconds=90.0,
            round2_mcq_generation_timeout_seconds=180.0,
            round2_max_retry_passes=3,
            round2_max_mcq_rewrites=2,
            round2_generation_budget_seconds=420.0,
        ),
    )

    accepted_mcqs = {}
    accepted_evidence = {}
    for idx in range(16):
        slot_id = f"q_{idx + 1}"
        tier = "easy" if idx < 10 else ("medium" if idx < 15 else "hard")
        accepted_mcqs[idx] = {
            "id": slot_id,
            "type": "mcq",
            "difficulty": tier,
            "points": 3 if tier == "easy" else 5,
            "topic": f"Topic {idx + 1}",
            "question": f"Carried question {idx + 1}?",
            "options": ["A", "B", "C", "D"],
            "correct_index": 0,
            "explanation": "Carried explanation.",
        }
        accepted_evidence[slot_id] = {
            "slot": slot_id,
            "tier": tier,
            "pass": "initial",
            "stage": "accepted",
            "accepted": True,
            "issues": [],
        }

    carried_coding = [
        {"id": "c_1", "title": "Code 1", "difficulty": "easy", "type": "coding"},
        {"id": "c_2", "title": "Code 2", "difficulty": "medium", "type": "coding"},
    ]
    carryover = {
        "accepted_mcqs_by_slot": accepted_mcqs,
        "accepted_gate_records_by_slot": accepted_evidence,
        "rejections": [
            {"slot": "q_17", "stage": "review", "issues": ["Too easy for hard slot"]},
            {"slot": "q_18", "stage": "review", "issues": ["Ambiguous option"]},
        ],
        "last_question_by_slot": {"q_17": "Old q17?", "q_18": "Old q18?"},
        "raw_coding": carried_coding,
        "coding_meta": {"model_used": "gemini-3.5-flash-lite"},
        "mcq_meta": {"model_used": "gemini-3.5-flash-lite"},
    }

    rewrite_calls = []

    def fake_rewrite(specs, *_args, **_kwargs):
        rewrite_calls.append(specs)
        return [
            {
                "id": spec["slot"],
                "difficulty": spec["difficulty"],
                "topic": spec["topic"],
                "question": f"Fresh {spec['slot']}?",
                "options": ["Opt 1", "Opt 2", "Opt 3", "Opt 4"],
                "correct_index": 1,
                "explanation": "Fresh explanation.",
            }
            for spec in specs
        ]

    monkeypatch.setattr(
        quiz_generator,
        "_generate_mcqs_call",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("Must not re-run Call 1")),
    )
    monkeypatch.setattr(
        quiz_generator,
        "_generate_coding_call",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("Must not re-run Call 2")),
    )
    monkeypatch.setattr(quiz_generator, "_regenerate_mcq_slots_call", fake_rewrite)
    monkeypatch.setattr(
        quiz_generator,
        "_validate_mcqs_call",
        lambda cands, *a, **k: {str(q["id"]): int(q["correct_index"]) for q in cands},
    )
    monkeypatch.setattr(
        quiz_generator,
        "_review_mcqs_call",
        lambda cands, *a, **k: {
            str(q["id"]): {
                "verdict": "accept",
                "difficulty_vote": q["difficulty"],
                "minimum_experience_years": 2.0,
                "confidence": 0.95,
                "issue_type": "none",
                "reason": "Clean.",
            }
            for q in cands
        },
    )
    monkeypatch.setattr(
        quiz_generator,
        "validate_coding_problem",
        lambda prob: (True, "", dict(prob)),
    )

    mcqs, coding, audit = quiz_generator.generate_dynamic_assessment_parallel(
        role_title="Cloud DevOps Engineer",
        role_description="Build infra",
        skills_required=["Docker", "Kubernetes"],
        application_id="app-carry",
        blueprint={
            "easy_topics": ["Linux", "Docker"],
            "medium_topics": ["Kubernetes", "Terraform"],
            "hard_topics": ["Distributed Systems", "SRE"],
            "coding_topics": ["Parsing"],
        },
        fallback_mcq_provider=lambda *a, **k: ([], []),
        fallback_coding_provider=lambda *a, **k: [],
        carryover_state=carryover,
    )

    assert len(rewrite_calls) == 1
    assert [s["slot"] for s in rewrite_calls[0]] == ["q_17", "q_18"]
    assert len(mcqs) == 18
    assert len(coding) == 2
    assert audit["llm_mcq_count"] == 18
    assert audit["bank_mcq_count"] == 0
    assert {
        str(r["slot"])
        for r in audit["mcq_quality_gate"]["questions"]
        if r.get("accepted") is True
    } == {f"q_{i}" for i in range(1, 19)}


def test_round2_rewrite_retries_once_when_transient_failure_returns_none(monkeypatch):
    monkeypatch.setattr(quiz_generator, "is_round2_llm_breaker_open", lambda: False)
    monkeypatch.setattr(quiz_generator, "record_fallback", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        quiz_generator,
        "get_settings",
        lambda: SimpleNamespace(
            gemini_api_key="test-key",
            gemini_model_list=["lite-model"],
            gemini_review_model_list=["strong-model"],
            round2_llm_timeout_seconds=90.0,
            round2_mcq_generation_timeout_seconds=180.0,
            round2_max_retry_passes=3,
            round2_max_mcq_rewrites=3,
            round2_generation_budget_seconds=420.0,
        ),
    )

    accepted_mcqs = {}
    accepted_evidence = {}
    for idx in range(17):
        slot_id = f"q_{idx + 1}"
        tier = "easy" if idx < 10 else ("medium" if idx < 15 else "hard")
        accepted_mcqs[idx] = {
            "id": slot_id,
            "type": "mcq",
            "difficulty": tier,
            "points": 3 if tier == "easy" else 5,
            "topic": f"Topic {idx + 1}",
            "question": f"Carried question {idx + 1}?",
            "options": ["A", "B", "C", "D"],
            "correct_index": 0,
            "explanation": "Carried explanation.",
        }
        accepted_evidence[slot_id] = {
            "slot": slot_id,
            "tier": tier,
            "pass": "initial",
            "stage": "accepted",
            "accepted": True,
            "issues": [],
        }

    calls = {"count": 0}

    def flaky_rewrite(specs, *_args, **_kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            return None  # Transient outage on first rewrite attempt
        return [
            {
                "id": spec["slot"],
                "difficulty": spec["difficulty"],
                "topic": spec["topic"],
                "question": f"Recovered {spec['slot']}?",
                "options": ["Opt 1", "Opt 2", "Opt 3", "Opt 4"],
                "correct_index": 2,
                "explanation": "Recovered explanation.",
            }
            for spec in specs
        ]

    monkeypatch.setattr(quiz_generator, "_regenerate_mcq_slots_call", flaky_rewrite)
    monkeypatch.setattr(
        quiz_generator,
        "_validate_mcqs_call",
        lambda cands, *a, **k: {str(q["id"]): int(q["correct_index"]) for q in cands},
    )
    monkeypatch.setattr(
        quiz_generator,
        "_review_mcqs_call",
        lambda cands, *a, **k: {
            str(q["id"]): {
                "verdict": "accept",
                "difficulty_vote": q["difficulty"],
                "minimum_experience_years": 2.0,
                "confidence": 0.95,
                "issue_type": "none",
                "reason": "Clean.",
            }
            for q in cands
        },
    )
    monkeypatch.setattr(
        quiz_generator,
        "validate_coding_problem",
        lambda prob: (True, "", dict(prob)),
    )

    mcqs, _coding, audit = quiz_generator.generate_dynamic_assessment_parallel(
        role_title="Cloud DevOps Engineer",
        role_description="Build infra",
        skills_required=["Docker", "Kubernetes"],
        application_id="app-rewrite-retry",
        blueprint={
            "easy_topics": ["Linux", "Docker"],
            "medium_topics": ["Kubernetes", "Terraform"],
            "hard_topics": ["Distributed Systems", "SRE"],
            "coding_topics": ["Parsing"],
        },
        fallback_mcq_provider=lambda *a, **k: ([], []),
        fallback_coding_provider=lambda *a, **k: [],
        carryover_state={
            "accepted_mcqs_by_slot": accepted_mcqs,
            "accepted_gate_records_by_slot": accepted_evidence,
            "rejections": [{"slot": "q_18", "stage": "review", "issues": ["Difficulty mismatch"]}],
            "raw_coding": [
                {"id": "c_1", "title": "Code 1", "difficulty": "easy", "type": "coding"},
                {"id": "c_2", "title": "Code 2", "difficulty": "medium", "type": "coding"},
            ],
        },
    )

    assert calls["count"] == 2
    assert len(mcqs) == 18
    assert audit["llm_mcq_count"] == 18
    assert audit["bank_mcq_count"] == 0


def test_generation_failure_is_retried_only_after_the_cooldown(monkeypatch):
    failed_at = datetime.now(timezone.utc)
    client = _RoundClient(
        {
            "application_id": "app-cooldown",
            "round_number": 2,
            "round_status": "Pending",
            "details": {
                "generation_status": "generation_failed",
                "generation_error": "No approved questions. Retry generation.",
                "generation_retryable": True,
                "generation_failed_at": failed_at.isoformat(),
            },
        }
    )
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
    enqueued: list[str] = []
    monkeypatch.setattr(
        quiz_service,
        "enqueue_assessment_generation",
        lambda application_id, *_a, **_k: enqueued.append(application_id) or True,
    )

    first = quiz_service.get_quiz_status_for_application(
        "app-cooldown", {"user_id": "cand-1"}
    )

    assert first["generation_status"] == "generation_failed"
    assert first["generation_retryable"] is True
    assert "retry" in first["generation_error"].lower()
    assert first["is_ready"] is False
    assert enqueued == []

    client.row["details"]["generation_failed_at"] = (
        failed_at
        - timedelta(seconds=quiz_service.GENERATION_RETRY_COOLDOWN_SECONDS + 1)
    ).isoformat()
    second = quiz_service.get_quiz_status_for_application(
        "app-cooldown", {"user_id": "cand-1"}
    )

    assert second["generation_status"] == "queued"
    assert enqueued == ["app-cooldown"]


def test_quiz_get_returns_a_clear_retry_error_instead_of_an_unapproved_package(
    monkeypatch,
):
    client = _RoundClient()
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
    monkeypatch.setattr(quiz_service, "ensure_code_execution_available", lambda: None)
    monkeypatch.setattr(
        quiz_service,
        "_build_or_load_assessment_package",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssessmentGenerationError(
                "Round 2 could not produce a fully approved assessment. Retry generation."
            )
        ),
    )
    enqueued: list[str] = []
    monkeypatch.setattr(
        quiz_service,
        "enqueue_assessment_generation",
        lambda application_id, *_a, **_k: enqueued.append(application_id),
    )

    result = quiz_service.get_quiz_for_application(
        "app-failed", {"user_id": "cand-1"}
    )

    assert result["is_ready"] is False
    assert result["generation_status"] == "generation_failed"
    assert result["generation_retryable"] is True
    assert "retry" in result["generation_error"].lower()
    assert result["questions"] == []
    assert enqueued == []


# ---------------------------------------------------------------------------
# R2 serve-time guard: cached, not-started packages must prove gate evidence
# ---------------------------------------------------------------------------


def _cached_mcq_details(*, evidence: str = "complete") -> dict:
    """A ready-looking cached package with a configurable gate audit."""

    mcqs = [_mcq(index) for index in range(1, 19)]
    questions = [
        {
            "index": index,
            "id": question["id"],
            "type": "mcq",
            "difficulty": question["difficulty"],
            "points": question["points"],
            "topic": question["topic"],
            "title": question["question"][:60],
            "description": question["question"],
            "options": question["options"],
        }
        for index, question in enumerate(mcqs, start=1)
    ]
    solutions = {
        question["id"]: {
            "type": "mcq",
            "correct_index": question["correct_index"],
            "explanation": question["explanation"],
            "points": question["points"],
        }
        for question in mcqs
    }
    details = {
        "package_id": "cached-pkg",
        "questions": questions,
        "solutions": solutions,
        "total_questions": len(questions),
        "generation_status": "ready",
        "source": "gemini_dynamic",
        "llm_mcq_count": 18,
        "bank_mcq_count": 0,
        "session_locked": True,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        "time_limit_minutes": 60,
        "threshold_score": 80,
    }
    if evidence == "complete":
        details["mcq_quality_gate"] = {
            "questions": [
                {
                    "pass": "initial",
                    "slot": question["id"],
                    "tier": question["difficulty"],
                    "accepted": True,
                }
                for question in mcqs
            ]
        }
    elif evidence == "mistiered":
        # Old promotion path: two medium items were served as hard.
        details["mcq_quality_gate"] = {
            "questions": [
                {
                    "pass": "initial",
                    "slot": question["id"],
                    "tier": (
                        "medium"
                        if question["id"] in {"q_16", "q_18"}
                        else question["difficulty"]
                    ),
                    "accepted": True,
                }
                for question in mcqs
            ]
        }
    return details


def _patch_cached_quiz(monkeypatch, client):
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
    monkeypatch.setattr(quiz_service, "ensure_code_execution_available", lambda: None)


@pytest.mark.parametrize("evidence", ["missing", "mistiered"])
def test_cached_unevidenced_package_is_not_served_by_get(monkeypatch, evidence):
    client = _RoundClient(
        {"round_status": "Pending", "details": _cached_mcq_details(evidence=evidence)}
    )
    _patch_cached_quiz(monkeypatch, client)

    result = quiz_service.get_quiz_for_application(
        "app-cached", {"user_id": "cand-1"}
    )

    assert result["is_ready"] is False
    assert result["generation_status"] == "generation_failed"
    assert result["generation_retryable"] is True
    assert "retry" in result["generation_error"].lower()
    assert result["questions"] == []
    # The stale package is archived, not served again on the next retry.
    assert "questions" not in client.row["details"]
    assert client.row["details"]["generation_status"] == "generation_failed"
    assert client.row["details"]["package_history"][0]["package_id"] == "cached-pkg"


@pytest.mark.parametrize("evidence", ["missing", "mistiered"])
def test_cached_unevidenced_package_is_not_reported_ready(monkeypatch, evidence):
    client = _RoundClient(
        {"round_status": "Pending", "details": _cached_mcq_details(evidence=evidence)}
    )
    _patch_cached_quiz(monkeypatch, client)

    result = quiz_service.get_quiz_status_for_application(
        "app-cached", {"user_id": "cand-1"}
    )

    assert result["is_ready"] is False
    assert result["generation_status"] == "generation_failed"
    assert result["generation_retryable"] is True
    assert "retry" in result["generation_error"].lower()


def test_cached_unevidenced_package_cannot_be_started(monkeypatch):
    client = _RoundClient(
        {"round_status": "Pending", "details": _cached_mcq_details(evidence="missing")}
    )
    _patch_cached_quiz(monkeypatch, client)

    with pytest.raises(HTTPException) as excinfo:
        quiz_service.start_quiz_for_application(
            "app-cached", {"user_id": "cand-1"}
        )

    assert excinfo.value.status_code == 409
    assert "failed quality verification" in str(excinfo.value.detail).lower()
    assert "started_at" not in client.row


def test_cached_package_with_complete_evidence_is_served(monkeypatch):
    client = _RoundClient(
        {"round_status": "Pending", "details": _cached_mcq_details(evidence="complete")}
    )
    _patch_cached_quiz(monkeypatch, client)

    result = quiz_service.get_quiz_for_application(
        "app-cached", {"user_id": "cand-1"}
    )

    assert result["is_ready"] is True
    assert result["generation_status"] == "ready"
    assert len(result["questions"]) == 18
    assert result["package_id"] == "cached-pkg"


def test_package_builder_regenerates_a_cached_unevidenced_package(monkeypatch):
    client = _RoundClient(
        {"round_status": "Pending", "details": _cached_mcq_details(evidence="missing")}
    )
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: client)
    monkeypatch.setattr(quiz_service, "ensure_code_execution_available", lambda: None)

    generated: list[str] = []

    def fake_dynamic(**_kwargs):
        generated.append("called")
        mcqs = [_mcq(index) for index in range(1, 19)]
        audit = {
            "source": "gemini_dynamic",
            "llm_mcq_count": 18,
            "bank_mcq_count": 0,
            "llm_coding_count": 2,
            "bank_coding_count": 0,
            "model_used": "test-model",
            "fallback_records": [],
            "mcq_quality_gate": {
                "questions": [
                    {
                        "pass": "initial",
                        "slot": question["id"],
                        "tier": question["difficulty"],
                        "accepted": True,
                    }
                    for question in mcqs
                ]
            },
        }
        return mcqs, [{**item, "type": "coding"} for item in _coding()], audit

    monkeypatch.setattr(
        quiz_service, "_generate_dynamic_questions_via_gemini", fake_dynamic
    )

    result = quiz_service._build_or_load_assessment_package(
        {"id": "app-cached", "candidate_name": "Ada"},
        {"title": "Cloud DevOps Engineer"},
    )

    assert generated == ["called"]
    assert result["round"]["details"]["generation_status"] == "ready"
    assert len(result["questions"]) == 20
    assert (
        client.row["details"]["mcq_quality_gate"]["questions"][0]["accepted"] is True
    )
    archived = client.row["details"]["package_history"]
    assert any(entry["package_id"] == "cached-pkg" for entry in archived)


# ---------------------------------------------------------------------------
# R9: strict rewrite schema and slot matching
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        {
            # The audit's malformed rewrite: no id, question, options or
            # difficulty.
            "correct_index": 1,
            "explanation": "This is the only field the model returned.",
        },
        {
            "id": "",
            "difficulty": "medium",
            "question": "Which command?",
            "options": ["a", "b", "c", "d"],
            "correct_index": 1,
        },
        {
            "id": "q_5",
            "difficulty": "medium",
            "question": "",
            "options": ["a", "b", "c", "d"],
            "correct_index": 1,
        },
        {
            "id": "q_5",
            "difficulty": "medium",
            "question": "Which command?",
            "options": ["a", "b", "c"],
            "correct_index": 1,
        },
        {
            "id": "q_5",
            "difficulty": "medium",
            "question": "Which command?",
            "options": ["a", "b", "c", "d"],
            "correct_index": 4,
        },
        {
            "id": "q_5",
            "question": "Which command?",
            "options": ["a", "b", "c", "d"],
            "correct_index": 1,
        },
    ],
)
def test_rewrite_schema_rejects_incomplete_questions(payload):
    with pytest.raises(ValidationError):
        McqQuestionItem.model_validate(payload)


def test_rewrite_schema_accepts_a_complete_question():
    item = McqQuestionItem.model_validate(
        {
            "id": "q_5",
            "difficulty": "Hard",
            "question": "Which command?",
            "options": ["a", "b", "c", "d"],
            "correct_index": 3,
            "explanation": "Option 3 is the documented command.",
        }
    )
    assert item.id == "q_5"
    assert item.difficulty == "hard"
    assert item.options == ["a", "b", "c", "d"]


def test_rewrite_parser_drops_malformed_items(monkeypatch):
    bad = {"correct_index": 1, "explanation": "missing the question"}
    good = {
        "id": "q_5",
        "difficulty": "easy",
        "question": "Which command lists files?",
        "options": ["ls", "cd", "pwd", "mv"],
        "correct_index": 0,
        "explanation": "ls lists directory contents.",
    }
    result = SimpleNamespace(
        to_dict=lambda: {"mcqs": [bad, good]},
        model_used="test-model",
    )
    monkeypatch.setattr(quiz_generator, "call_llm", lambda **_kwargs: result)

    rewritten = quiz_generator._regenerate_mcq_slots_call(
        [{"slot": "q_5", "difficulty": "easy", "topic": "Linux", "issues": ["bad"]}],
        "Engineer",
        "Builds things",
        ["Linux"],
        ["test-model"],
        "test-key",
    )

    assert [item["id"] for item in rewritten] == ["q_5"]


def test_rewrite_only_fills_the_slots_it_was_asked_to_repair(monkeypatch):
    """A rewrite for q_5 must not be positional-pasted into q_8."""

    initial = [_mcq(index) for index in range(1, 19)]
    for index in (5, 8):
        initial[index - 1] = _mcq(index, question="Tiny?")

    rewrite = [
        _mcq(5, question="Which Linux command lists directory contents?"),
        _mcq(99, question="What does a DNS A record map to?"),
    ]

    with (
        patch.object(quiz_generator, "get_settings", return_value=_settings()),
        patch.object(quiz_generator, "_generate_mcqs_call", return_value=initial),
        patch.object(quiz_generator, "_validate_mcqs_call", side_effect=_blind_answers),
        patch.object(
            quiz_generator,
            "_review_mcqs_call",
            side_effect=lambda mcqs, *a, **k: _review_accepts(mcqs),
        ),
        patch.object(
            quiz_generator, "_regenerate_mcq_slots_call", return_value=rewrite
        ),
        patch.object(quiz_generator, "_generate_coding_call", return_value=_coding()),
        patch.object(quiz_generator, "validate_coding_problem", side_effect=_valid_coding),
    ):
        mcqs, _, audit = generate_dynamic_assessment_parallel(
            role_title="Cloud DevOps Engineer",
            role_description="Runs cloud infrastructure.",
            skills_required=["AWS", "Kubernetes"],
            application_id="app-rewrite-slot",
            blueprint={
                "domain_counts": {"cloud": 15},
                "core_cs": ["os", "net", "dsa"],
            },
            fallback_mcq_provider=lambda *args, **kwargs: (_bank_mcqs(), []),
            fallback_coding_provider=None,
        )

    by_id = {q["id"]: q for q in mcqs}
    assert "DNS A record" not in by_id["q_8"]["question"]
    assert by_id["q_8"]["question"].startswith("Bank question")

    evidence = audit["mcq_quality_gate"]["questions"]
    assert not any(
        record.get("slot") == "q_8" and record.get("pass") == "rewrite"
        for record in evidence
    )
    assert any(
        record.get("slot") == "q_8"
        and record.get("pass") == "bank"
        and record.get("accepted") is True
        for record in evidence
    )


# ---------------------------------------------------------------------------
# N1: submit requires a started assessment
# ---------------------------------------------------------------------------


def _started_details(*, started_minutes_ago: int = 5) -> dict:
    started = datetime.now(timezone.utc) - timedelta(minutes=started_minutes_ago)
    expires = started + timedelta(minutes=quiz_service.TIME_LIMIT_MINUTES)
    return {
        "package_id": "pkg-n1",
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat(),
        "assessment_started_at": started.isoformat(),
        "assessment_expires_at": expires.isoformat(),
        "questions": [
            {
                "id": "q_1",
                "type": "mcq",
                "difficulty": "easy",
                "points": 3,
                "options": ["right", "wrong", "other", "last"],
                "index": 1,
            }
        ],
        "solutions": {"q_1": {"correct_index": 0, "explanation": "right"}},
    }


def _patch_submit(monkeypatch, row: dict):
    client = _RoundClient(row)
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
    monkeypatch.setattr(quiz_service, "ensure_code_execution_available", lambda: None)
    monkeypatch.setattr(
        quiz_service, "invalidate_application_list_cache", lambda: None
    )
    return client


def test_submit_without_start_rejected(monkeypatch):
    details = _started_details()
    details.pop("assessment_started_at")
    details.pop("assessment_expires_at")
    client = _patch_submit(
        monkeypatch,
        {
            "application_id": "app-n1",
            "round_number": 2,
            "round_status": "Pending",
            "details": details,
        },
    )

    with pytest.raises(HTTPException) as excinfo:
        quiz_service.submit_quiz_for_application(
            "app-n1",
            {"user_id": "cand-1"},
            {"mcq": {"q_1": 0}},
        )

    assert excinfo.value.status_code == 409
    assert "start" in str(excinfo.value.detail).lower()
    assert client.writes == []


def test_submit_after_the_server_deadline_still_rejected(monkeypatch):
    details = _started_details(started_minutes_ago=quiz_service.TIME_LIMIT_MINUTES + 10)
    client = _patch_submit(
        monkeypatch,
        {
            "application_id": "app-n1",
            "round_number": 2,
            "round_status": "In Progress",
            "started_at": details["assessment_started_at"],
            "details": details,
        },
    )

    with pytest.raises(HTTPException) as excinfo:
        quiz_service.submit_quiz_for_application(
            "app-n1",
            {"user_id": "cand-1"},
            {"mcq": {"q_1": 0}},
        )

    assert excinfo.value.status_code == 403
    assert "expired" in str(excinfo.value.detail).lower()
    # R2-09: expired unsubmitted attempt is auto-finalized as Failed (0) / Rejected rather than
    # grading candidate answers or staying stuck In Progress.
    round_writes = [w[2] for w in client.writes if w[0] == "application_rounds"]
    app_writes = [w[2] for w in client.writes if w[0] == "applications"]
    assert len(round_writes) == 1
    assert round_writes[0]["round_status"] == "Failed"
    assert round_writes[0]["score"] == 0.0
    assert (round_writes[0].get("details") or {}).get("expired_auto_submitted") is True
    assert len(app_writes) == 1
    assert app_writes[0]["decision_status"] == "Rejected"
    assert app_writes[0]["current_stage"] == "Closed"


# ---------------------------------------------------------------------------
# Option A: Expanded pre-audited bank, randomized draws, zero-Gemini fallback & circuit breaker
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "role_title",
    [
        "Cloud DevOps Engineer",
        "Data Scientist",
        "AI / ML Engineer",
        "Cybersecurity Engineer",
        "Full Stack Developer",
    ],
)
def test_static_bank_pool_passes_deterministic_quality_checks_across_all_roles(role_title):
    pool, coding = quiz_service._get_fallback_question_pool(None, role_title)

    easy = [q for q in pool if q["difficulty"] == "easy"]
    medium = [q for q in pool if q["difficulty"] == "medium"]
    hard = [q for q in pool if q["difficulty"] == "hard"]

    assert len(easy) >= 14
    assert len(medium) >= 8
    assert len(hard) >= 5
    assert len(coding) == 2

    for q in pool:
        assert quiz_generator.validate_mcq_quality(q, q["difficulty"]) == [], (
            f"{role_title} bank item {q.get('id')} failed deterministic validation"
        )


def test_static_bank_draws_randomized_questions_across_runs():
    seen_sets = []
    for _ in range(8):
        mcqs, _ = quiz_service._get_fallback_questions(None, "Cloud DevOps Engineer")
        seen_sets.append(tuple(sorted(str(q["question"]) for q in mcqs)))

    # Multiple randomized runs must not freeze onto a single routine 18-question list.
    assert len(set(seen_sets)) >= 2

    # Unseen questions must be chosen before prior_stems when building a fresh bank draw.
    pool, _ = quiz_service._get_fallback_question_pool(None, "Cloud DevOps Engineer")
    prior_hard = [q["question"] for q in pool if q["difficulty"] == "hard"][:2]
    drawn, _ = quiz_service._get_fallback_questions(
        None,
        "Cloud DevOps Engineer",
        prior_stems=prior_hard,
    )
    drawn_hard = {q["question"] for q in drawn if q["difficulty"] == "hard"}
    # Because there are 5 hard items and only 2 were in prior_hard, all 3 drawn hard
    # items must come from the 3 unseen items!
    assert drawn_hard.isdisjoint(set(prior_hard))


def test_bank_fallback_never_invokes_gemini_validation_or_review():
    quiz_generator.reset_round2_llm_breaker()
    coding_calls = 0

    def fail_coding(*_args, **_kwargs):
        nonlocal coding_calls
        coding_calls += 1
        return None

    with (
        patch.object(quiz_generator, "get_settings", return_value=_settings()),
        patch.object(quiz_generator, "_generate_mcqs_call", return_value=None),
        patch.object(quiz_generator, "_generate_coding_call", side_effect=fail_coding),
        patch.object(
            quiz_generator,
            "_validate_mcqs_call",
            side_effect=AssertionError("_validate_mcqs_call must not run on static bank"),
        ),
        patch.object(
            quiz_generator,
            "_review_mcqs_call",
            side_effect=AssertionError("_review_mcqs_call must not run on static bank"),
        ),
        patch.object(
            quiz_generator,
            "_regenerate_mcq_slots_call",
            side_effect=AssertionError("_regenerate_mcq_slots_call must not run on static bank"),
        ),
    ):
        mcqs, coding, audit = generate_dynamic_assessment_parallel(
            role_title="Cloud DevOps Engineer",
            role_description="Runs cloud infrastructure.",
            skills_required=["AWS", "Kubernetes"],
            application_id="app-bank-zero-gemini",
            blueprint={
                "domain_counts": {"cloud": 15},
                "core_cs": ["os", "net", "dsa"],
            },
            fallback_mcq_provider=quiz_service._get_fallback_question_pool,
            fallback_coding_provider=quiz_service._build_role_coding_problems,
        )

    assert len(mcqs) == 18
    assert len(coding) == 2
    assert sum(1 for q in mcqs if q["difficulty"] == "easy") == 10
    assert sum(1 for q in mcqs if q["difficulty"] == "medium") == 5
    assert sum(1 for q in mcqs if q["difficulty"] == "hard") == 3
    assert coding_calls == 1  # No redundant coding retry when Call 2 returned None
    assert audit["preaudited_bank_fallback"] is True
    assert audit["llm_mcq_count"] == 0
    assert audit["bank_mcq_count"] == 18
    assert audit["source"] == "fallback_pool"
    assert all(
        r["stage"] == "preaudited_bank" and r["accepted"] is True
        for r in audit["mcq_quality_gate"]["questions"]
    )


def test_round2_circuit_breaker_skips_gemini_until_cooldown_expires(monkeypatch):
    quiz_generator.reset_round2_llm_breaker()
    breaker_settings = SimpleNamespace(
        gemini_api_key="test-key",
        gemini_model_list=["test-model"],
        gemini_review_model_list=["test-model"],
        round2_llm_timeout_seconds=10.0,
        round2_max_retry_passes=1,
        round2_generation_budget_seconds=60.0,
        round2_breaker_failures=2,
        round2_breaker_cooldown_seconds=300.0,
    )
    monkeypatch.setattr(quiz_generator, "get_settings", lambda: breaker_settings)

    assert quiz_generator.is_round2_llm_breaker_open() is False
    quiz_generator.record_round2_llm_failure("503 UNAVAILABLE #1")
    assert quiz_generator.is_round2_llm_breaker_open() is False
    opened = quiz_generator.record_round2_llm_failure("503 UNAVAILABLE #2")
    assert opened is True
    assert quiz_generator.is_round2_llm_breaker_open() is True

    with (
        patch.object(
            quiz_generator,
            "_generate_mcqs_call",
            side_effect=AssertionError("LLM must be skipped while breaker is open"),
        ),
        patch.object(
            quiz_generator,
            "_generate_coding_call",
            side_effect=AssertionError("LLM coding must be skipped while breaker is open"),
        ),
        patch.object(
            quiz_generator,
            "_validate_mcqs_call",
            side_effect=AssertionError("LLM blind validation must be skipped"),
        ),
        patch.object(
            quiz_generator,
            "_review_mcqs_call",
            side_effect=AssertionError("LLM review must be skipped"),
        ),
    ):
        mcqs, coding, audit = generate_dynamic_assessment_parallel(
            role_title="Data Scientist",
            role_description="Builds analytical pipelines.",
            skills_required=["SQL", "Python"],
            application_id="app-breaker-open",
            blueprint={"domain_counts": {"sql": 15}, "core_cs": ["os", "dsa", "db"]},
            fallback_mcq_provider=quiz_service._get_fallback_question_pool,
            fallback_coding_provider=quiz_service._build_role_coding_problems,
        )

    assert len(mcqs) == 18
    assert len(coding) == 2
    assert audit["preaudited_bank_fallback"] is True
    assert audit["breaker_open"] is True
    quiz_generator.reset_round2_llm_breaker()


def test_preaudited_bank_fallback_package_is_served_ready_and_reused(monkeypatch):
    bank_mcqs, bank_coding = quiz_service._get_fallback_questions(
        None, "Cloud DevOps Engineer"
    )
    audit = {
        "source": "fallback_pool",
        "preaudited_bank_fallback": True,
        "llm_mcq_count": 0,
        "bank_mcq_count": 18,
        "llm_coding_count": 0,
        "bank_coding_count": 2,
        "model_used": "preaudited_static_bank",
        "fallback_records": [],
        "mcq_quality_gate": {
            "questions": [
                {
                    "pass": "bank",
                    "slot": f"q_{i}",
                    "tier": q["difficulty"],
                    "stage": "preaudited_bank",
                    "preaudited_bank": True,
                    "accepted": True,
                }
                for i, q in enumerate(bank_mcqs, start=1)
            ]
        },
    }
    # Assign q_1..q_18 ids so evidence aligns with the built package.
    for i, q in enumerate(bank_mcqs, start=1):
        q["id"] = f"q_{i}"

    client = _RoundClient()
    _patch_cached_quiz(monkeypatch, client)
    call_count = 0

    def fake_dynamic(**_kwargs):
        nonlocal call_count
        call_count += 1
        return bank_mcqs, bank_coding, audit

    monkeypatch.setattr(quiz_service, "_generate_dynamic_questions_via_gemini", fake_dynamic)

    pkg = quiz_service._build_or_load_assessment_package(
        {"id": "app-bank-ready", "candidate_name": "Saroj"},
        {"title": "Cloud DevOps Engineer"},
    )
    assert len(pkg["questions"]) == 20
    assert client.row["details"]["preaudited_bank_fallback"] is True
    assert client.row["details"]["generation_status"] == "ready"

    status = quiz_service.get_quiz_status_for_application("app-bank-ready", {"user_id": "cand-1"})
    assert status["is_ready"] is True

    fetched = quiz_service.get_quiz_for_application("app-bank-ready", {"user_id": "cand-1"})
    assert fetched["is_ready"] is True
    assert len(fetched["questions"]) == 20
    # Reused ready pre-audited bank package without re-invoking generation.
    assert call_count == 1


def test_second_mcq_rewrite_pass_recovers_hard_slot_with_context():
    quiz_generator.reset_round2_llm_breaker()
    initial = [_mcq(index) for index in range(1, 19)]
    initial[16] = _mcq(
        17,
        difficulty="hard",
        question="Why is Terraform remote state locking useful for teams?",
    )
    rewrite_calls = []

    def fake_rewrite(specs, *_args, **_kwargs):
        rewrite_calls.append(specs)
        if len(rewrite_calls) == 1:
            return [
                _mcq(
                    17,
                    difficulty="hard",
                    question="Why does AWS VPC peering require route table updates?",
                )
            ]
        return [
            _mcq(
                17,
                difficulty="hard",
                question=(
                    "A terraform apply fails with Error acquiring the state lock "
                    "showing LockID from an aborted runner 4 hours ago. What is "
                    "the safest recovery step after confirming no pipeline runs?"
                ),
                explanation="Verify no active apply is running, then release with terraform force-unlock.",
            )
        ]

    def fake_review(mcqs, *_args, **_kwargs):
        reviews = _review_accepts(mcqs)
        for q in mcqs:
            if q["id"] == "q_17" and "LockID" not in q["question"]:
                reviews["q_17"] = {
                    "verdict": "accept",
                    "issue_type": "none",
                    "difficulty_vote": "medium",
                    "minimum_experience_years": 1.0,
                    "confidence": 0.95,
                    "reason": "Too generic for a hard slot.",
                }
        return reviews

    with (
        patch.object(quiz_generator, "get_settings", return_value=_settings()),
        patch.object(quiz_generator, "_generate_mcqs_call", return_value=initial),
        patch.object(quiz_generator, "_validate_mcqs_call", side_effect=_blind_answers),
        patch.object(quiz_generator, "_review_mcqs_call", side_effect=fake_review),
        patch.object(quiz_generator, "_regenerate_mcq_slots_call", side_effect=fake_rewrite),
        patch.object(quiz_generator, "_generate_coding_call", return_value=_coding()),
        patch.object(quiz_generator, "validate_coding_problem", side_effect=_valid_coding),
    ):
        mcqs, _, audit = generate_dynamic_assessment_parallel(
            role_title="Cloud DevOps Engineer",
            role_description="Runs cloud infrastructure.",
            skills_required=["AWS", "Terraform"],
            application_id="app-rewrite-2",
            blueprint={"domain_counts": {"cloud": 15}, "core_cs": ["os", "net", "dsa"]},
            fallback_mcq_provider=quiz_service._get_fallback_question_pool,
            fallback_coding_provider=quiz_service._build_role_coding_problems,
        )

    assert len(rewrite_calls) == 2
    assert rewrite_calls[0][0]["attempt_number"] == 1
    assert "Terraform remote state" in rewrite_calls[0][0]["previous_question"]
    assert rewrite_calls[1][0]["attempt_number"] == 2
    assert "VPC peering" in rewrite_calls[1][0]["previous_question"]
    assert audit["llm_mcq_count"] == 18
    assert audit["bank_mcq_count"] == 0
    assert audit["mcq_quality_gate"]["revised_accepted"] == 1
    assert any(
        r.get("pass") == "rewrite_2" and r.get("accepted") is True and r.get("slot") == "q_17"
        for r in audit["mcq_quality_gate"]["questions"]
    )
    assert len(mcqs) == 18


def test_regenerate_mcq_prompt_and_temp_for_second_hard_attempt(monkeypatch):
    captured = {}

    def fake_call_llm(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(
            to_dict=lambda: {"mcqs": []},
            model_used="test-model",
        )

    monkeypatch.setattr(quiz_generator, "call_llm", fake_call_llm)

    quiz_generator._regenerate_mcq_slots_call(
        [
            {
                "slot": "q_17",
                "difficulty": "hard",
                "topic": "Terraform",
                "previous_question": "Why does DynamoDB lock state?",
                "attempt_number": 2,
                "issues": ["Reviewer voted 'medium' for a hard slot"],
            }
        ],
        "Cloud DevOps Engineer",
        "Runs cloud infrastructure.",
        ["Terraform"],
        ["test-model"],
        "test-key",
    )

    assert captured["temperature"] == 0.6
    assert "HARD SLOT REQUIREMENT" in captured["prompt"]
    assert "Why does DynamoDB lock state?" in captured["prompt"]


def test_submit_leave_early_scores_answered_and_zeros_unanswered_round2(monkeypatch):
    details = _started_details(started_minutes_ago=5)
    mcqs = [_mcq(index) for index in range(1, 19)]
    details["questions"] = [
        {
            "id": q["id"],
            "type": "mcq",
            "difficulty": q["difficulty"],
            "points": q["points"],
            "options": q["options"],
            "index": index,
        }
        for index, q in enumerate(mcqs, start=1)
    ]
    details["solutions"] = {
        q["id"]: {"correct_index": q["correct_index"], "explanation": q["explanation"]}
        for q in mcqs
    }
    client = _patch_submit(
        monkeypatch,
        {
            "application_id": "app-leave-r2",
            "round_number": 2,
            "round_status": "In Progress",
            "started_at": details["assessment_started_at"],
            "details": details,
        },
    )
    # Candidate answered only 5 easy MCQs cleanly before leaving.
    partial_mcq = {f"q_{i}": 0 for i in range(1, 6)}
    result = quiz_service.submit_quiz_for_application(
        "app-leave-r2",
        {"user_id": "cand-1"},
        {"mcq": partial_mcq, "coding": {}},
        proctoring_log={"auto_submitted_reason": "candidate_left_round"},
    )

    # 5/10 easy (weight 20% -> 10.0), all 13 unanswered MCQs get 0.
    assert result["score"] == 10.0
    assert result["passed"] is False
    assert result["round_status"] == "Failed"
    breakdown_by_id = {item["id"]: item for item in result["details"]["breakdown"]}
    for qid in (f"q_{i}" for i in range(6, 19)):
        assert breakdown_by_id[qid]["points_earned"] == 0.0
    saved = [p for _t, action, p in client.writes if action == "upsert"][-1]
    assert saved["score"] == result["score"]
    assert saved["round_status"] == "Failed"
    assert saved["details"]["proctoring"]["auto_submitted_reason"] == "candidate_left_round"


def test_mcq_rewrite_escalates_to_non_lite_model_on_later_passes():
    assert quiz_generator._escalated_rewrite_models(
        ["gemini-flash-lite-latest", "gemini-3.5-flash-lite", "gemini-3.5-flash"]
    ) == ["gemini-3.5-flash", "gemini-flash-lite-latest", "gemini-3.5-flash-lite"]

    quiz_generator.reset_round2_llm_breaker()
    initial = [_mcq(index) for index in range(1, 19)]
    initial[17] = _mcq(18, difficulty="hard", question="What does VPC peering do?")
    model_chains_used = []

    def fake_rewrite(specs, _role, _desc, _skills, models, *_args, **_kwargs):
        model_chains_used.append(list(models))
        attempt = specs[0]["attempt_number"]
        if attempt < 3:
            return [_mcq(18, difficulty="hard", question=f"Generic AWS rule {attempt}?")]
        return [
            _mcq(
                18,
                difficulty="hard",
                question=(
                    "VPC-A (10.1.0.0/16) and VPC-B (10.2.0.0/16) show Active peering "
                    "status, yet ping between EC2-A and EC2-B times out while "
                    "Security Groups allow ICMP. Inspection of tcpdump on EC2-A shows "
                    "zero return packets. Which route table entry is missing?"
                ),
                explanation="Peered VPC subnets require symmetric routes via pcx-id in both route tables.",
            )
        ]

    def fake_review(mcqs, *_args, **_kwargs):
        reviews = _review_accepts(mcqs)
        for q in mcqs:
            if q["id"] == "q_18" and "pcx" not in q.get("explanation", ""):
                reviews["q_18"] = {
                    "verdict": "accept",
                    "issue_type": "none",
                    "difficulty_vote": "medium",
                    "minimum_experience_years": 1.0,
                    "confidence": 0.95,
                    "reason": "Too generic for hard.",
                }
        return reviews

    escalated_settings = SimpleNamespace(
        gemini_api_key="test-key",
        gemini_model_list=[
            "gemini-flash-lite-latest",
            "gemini-3.5-flash-lite",
            "gemini-3.5-flash",
        ],
        gemini_review_model_list=["gemini-3.5-flash"],
        round2_max_mcq_rewrites=4,
        round2_generation_budget_seconds=210.0,
    )
    with (
        patch.object(quiz_generator, "get_settings", return_value=escalated_settings),
        patch.object(quiz_generator, "_generate_mcqs_call", return_value=initial),
        patch.object(quiz_generator, "_validate_mcqs_call", side_effect=_blind_answers),
        patch.object(quiz_generator, "_review_mcqs_call", side_effect=fake_review),
        patch.object(quiz_generator, "_regenerate_mcq_slots_call", side_effect=fake_rewrite),
        patch.object(quiz_generator, "_generate_coding_call", return_value=_coding()),
        patch.object(quiz_generator, "validate_coding_problem", side_effect=_valid_coding),
    ):
        mcqs, _, audit = generate_dynamic_assessment_parallel(
            role_title="Cloud DevOps Engineer",
            role_description="Runs cloud infrastructure.",
            skills_required=["AWS"],
            application_id="app-escalate-3",
            blueprint={"domain_counts": {"cloud": 15}, "core_cs": ["os", "net", "dsa"]},
            fallback_mcq_provider=quiz_service._get_fallback_question_pool,
            fallback_coding_provider=quiz_service._build_role_coding_problems,
        )

    assert len(model_chains_used) == 3
    assert model_chains_used[0][0] == "gemini-flash-lite-latest"
    assert model_chains_used[1][0] == "gemini-3.5-flash"
    assert model_chains_used[2][0] == "gemini-3.5-flash"
    assert audit["llm_mcq_count"] == 18
    assert audit["bank_mcq_count"] == 0
    assert audit["source"] == "gemini_dynamic"
    assert len(mcqs) == 18

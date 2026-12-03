"""Regression tests for the Round 2 question-quality gate.

These tests pin the behaviour that should have caught the Q16/Q19 class of
question before it reached a candidate:

1. Deterministic checks reject a hard-tagged recall question and a stem whose
   stated resource contradicts the metric it names.
2. The LLM gate is fail-closed: a missing blind answer, a missing review, a
   rejected verdict, a wrong difficulty vote, an over-experienced question or
   low reviewer confidence all block the question.
3. A rejected slot is rewritten with feedback and kept if it then passes; if
   the rewrite fails, only that slot falls back to the bank.
4. Coding tests are checked against the problem's declared constraints, and
   sorted inputs stay sorted in the generated hidden suite.
5. A description with a bracketed format is rejected when its examples use
   bare values.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from backend.prompts.schemas import McqAnswerItem, McqReviewItem
from backend.services import quiz_generator
from backend.services.quiz_generator import (
    _declares_ordered_inputs,
    _evaluate_mcq_gate,
    _format_template_mismatch,
    _review_mcqs_once,
    _validate_mcqs_call,
    coding_expected_is_default,
    generate_boundary_and_large_inputs,
    generate_dynamic_assessment_parallel,
    validate_case_against_constraints,
    validate_coding_problem,
    validate_mcq_quality,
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
        or [f"documented-command-{index}", f"invalid-command-{index}", f"unrelated-command-{index}", f"deprecated-command-{index}"],
        "correct_index": correct_index,
        "topic": f"Topic{index}",
        "difficulty": tier,
        "points": 3 if tier == "easy" else 5,
        "explanation": explanation
        or f"Option {correct_index} is correct; the other options are documented but do not perform task {index}.",
    }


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


def _blind_answers(mcqs, *args, **kwargs):
    return {str(q.get("id")): int(q.get("correct_index")) for q in mcqs}


def _bank_mcqs() -> list[dict]:
    bank = []
    for index in range(1, 19):
        tier = "easy" if index <= 10 else ("medium" if index <= 15 else "hard")
        bank.append(
            {
                "id": f"bank_{index}",
                "question": f"Bank question {index}?",
                "options": [f"bank-{index}-a", f"bank-{index}-b", f"bank-{index}-c", f"bank-{index}-d"],
                "correct_index": 0,
                "topic": f"BankTopic{index}",
                "difficulty": tier,
                "points": 3 if tier == "easy" else 5,
                "explanation": "Bank questions are pre-reviewed.",
            }
        )
    return bank


def _settings() -> SimpleNamespace:
    return SimpleNamespace(
        gemini_api_key="test-key",
        gemini_model_list=["test-model"],
        gemini_review_model_list=["review-model"],
    )


# ---------------------------------------------------------------------------
# Deterministic checks
# ---------------------------------------------------------------------------

def test_hard_recall_question_is_rejected():
    recall = _mcq(
        16,
        difficulty="hard",
        question="Which command shows which process is listening on a TCP port?",
    )

    issues = validate_mcq_quality(recall, "hard")

    assert issues
    assert any("single-fact recall" in issue for issue in issues)


def test_hard_diagnostic_question_is_accepted():
    diagnostic = _mcq(
        16,
        difficulty="hard",
        question=(
            "A service fails to start after a deployment and systemd reports "
            "status=203/EXEC. What is the most likely cause?"
        ),
        options=["Missing execute permission", "Wrong HTTP port", "DNS failure", "Expired TLS certificate"],
        explanation="status=203/EXEC means systemd could not execute the binary, usually a permission or interpreter path issue.",
    )

    assert validate_mcq_quality(diagnostic, "hard") == []


def test_terraform_module_variable_false_premise_is_rejected():
    false_premise = _mcq(
        4,
        difficulty="easy",
        question=(
            "Which HCL meta-argument is used within a module block to pass input "
            "variables from the root configuration into that module?"
        ),
        options=[
            "Attributes corresponding to the variable names defined inside the module",
            "depends_on",
            "provider_override",
            "lifecycle",
        ],
        explanation="Module variables are passed as direct arguments matching their declared names.",
    )

    issues = validate_mcq_quality(false_premise, "easy")

    assert any("not HCL meta-arguments" in issue for issue in issues)


def test_jvm_question_without_java_version_is_rejected():
    ambiguous = _mcq(
        18,
        difficulty="hard",
        question=(
            "Pods crash during startup with OOMKilled. The container memory limit "
            "is 512Mi and the application JVM heap is unconfigured. What is the cause?"
        ),
        options=[
            "The JVM uses host memory ergonomics instead of the container cgroup limit",
            "The liveness probe allocates the heap",
            "The image has no swap",
            "The kernel page tables are exhausted",
        ],
        explanation="Older Java versions ignore cgroup limits and size the heap from host memory.",
    )

    issues = validate_mcq_quality(ambiguous, "hard")

    assert any("does not state" in issue and "Java version" in issue for issue in issues)


def test_jvm_question_with_stated_version_is_accepted():
    explicit = _mcq(
        18,
        difficulty="hard",
        question=(
            "Pods running Java 8 crash during startup with OOMKilled. The memory "
            "limit is 512Mi and the JVM heap is unconfigured. What is the cause?"
        ),
        options=[
            "Java 8 sizes the heap from host memory instead of the container cgroup limit",
            "The liveness probe allocates the heap",
            "The image has no swap",
            "The kernel page tables are exhausted",
        ],
        explanation="Java 8 is not container-aware and sizes the heap from host memory, exceeding 512Mi.",
    )

    assert validate_mcq_quality(explicit, "hard") == []


def test_shell_builtin_terminology_false_premise_is_rejected():
    q15 = _mcq(
        15,
        difficulty="medium",
        question=(
            "A production background script running on Ubuntu needs to ensure that "
            "a critical environment variable is safely exported, and if an unset "
            "variable is referenced anywhere in the script, execution should "
            "immediately terminate. Which two shell builtins should be set at the "
            "top of the script?"
        ),
        options=[
            "set -x and set -v",
            "set -f and set -n",
            "set -d and set -p",
            "set -e and set -u",
        ],
        correct_index=3,
        explanation=(
            "set -e exits on a failed command and set -u exits when an unset "
            "variable is expanded; both are options to the set builtin."
        ),
    )

    issues = validate_mcq_quality(q15, "medium")

    assert any("shell command" in issue or "export" in issue for issue in issues)


def test_mcq_quality_rejects_invalid_option_key_and_count():
    q = _mcq(11, difficulty="medium")
    q["correct_index"] = 4
    assert any("correct_index" in issue for issue in validate_mcq_quality(q, "medium"))

    short = _mcq(11, difficulty="medium", options=["a", "b", "c"])
    assert any(
        "exactly 4 options" in issue for issue in validate_mcq_quality(short, "medium")
    )

    duplicate = _mcq(
        11,
        difficulty="medium",
        options=["same", "same", "third", "fourth"],
    )
    assert any("not distinct" in issue for issue in validate_mcq_quality(duplicate, "medium"))


def test_cpu_stem_with_http_metric_is_rejected():
    inconsistent = _mcq(
        16,
        difficulty="hard",
        question=(
            "A Prometheus alerting rule triggers for high CPU utilization, but when "
            "you check the Grafana dashboard panel querying the exact same metric "
            "expression, the graph shows normal levels. Investigating further, you "
            "notice the alert query uses 'rate(http_requests_total[5m]) > 100' while "
            "the dashboard uses 'sum(http_requests_total)'. What is the root cause "
            "of this discrepancy?"
        ),
        options=[
            "Grafana applies an automatic logarithmic scaling transform to all counter metrics by default",
            "The alert evaluates per-series counter rates where individual endpoints exceeded the threshold, whereas the dashboard panel aggregates across all series masking individual spikes",
            "The alert evaluation engine uses client-side timezone offsets that conflict with UTC timestamps stored in Prometheus TSDB",
            "Prometheus alerts evaluate at a 1-minute resolution while Grafana dashboards render data using a 24-hour retention window",
        ],
        correct_index=1,
        explanation=(
            "Alert rules often evaluate individual time series (or grouped selectors) "
            "to detect localized anomalies, while un-aggregated dashboard queries sum "
            "across all dimensions, hiding high-cardinality spikes."
        ),
    )

    issues = validate_mcq_quality(inconsistent, "hard")

    assert any("measure a different resource" in issue for issue in issues)


# ---------------------------------------------------------------------------
# Fail-closed gate
# ---------------------------------------------------------------------------

def test_gate_rejects_missing_blind_answer():
    q = _mcq(1)
    accepted, rejections = _evaluate_mcq_gate(
        [q], {"q_1": "easy"}, {}, {"q_1": _review_accepts([q])["q_1"]}
    )

    assert accepted == []
    assert rejections[0]["stage"] == "blind_validation"
    assert "no answer" in rejections[0]["issues"][0].lower()


def test_gate_rejects_missing_review():
    q = _mcq(1)
    accepted, rejections = _evaluate_mcq_gate(
        [q], {"q_1": "easy"}, {"q_1": 0}, {}
    )

    assert accepted == []
    assert rejections[0]["stage"] == "content_review"
    assert "no verdict" in rejections[0]["issues"][0].lower()


def test_gate_rejects_wrong_key_difficulty_experience_and_low_confidence():
    q = _mcq(11, difficulty="medium")
    wrong_key, _ = _evaluate_mcq_gate(
        [q], {"q_11": "medium"}, {"q_11": 2}, {"q_11": _review_accepts([q])["q_11"]}
    )
    assert wrong_key == []

    wrong_difficulty = dict(_review_accepts([q])["q_11"])
    wrong_difficulty["difficulty_vote"] = "easy"
    _, diff_rejections = _evaluate_mcq_gate(
        [q], {"q_11": "medium"}, {"q_11": 0}, {"q_11": wrong_difficulty}
    )
    assert "voted 'easy'" in diff_rejections[0]["issues"][0]

    too_senior = dict(_review_accepts([q])["q_11"])
    too_senior["minimum_experience_years"] = 5
    _, senior_rejections = _evaluate_mcq_gate(
        [q], {"q_11": "medium"}, {"q_11": 0}, {"q_11": too_senior}
    )
    assert "0-3 band" in senior_rejections[0]["issues"][0]

    low_confidence = dict(_review_accepts([q])["q_11"])
    low_confidence["confidence"] = 0.2
    _, low_conf_rejections = _evaluate_mcq_gate(
        [q], {"q_11": "medium"}, {"q_11": 0}, {"q_11": low_confidence}
    )
    assert "below the 0.50 threshold" in low_conf_rejections[0]["issues"][0]


def test_gate_accepts_only_a_fully_passing_question():
    q = _mcq(11, difficulty="medium")
    accepted, rejections = _evaluate_mcq_gate(
        [q], {"q_11": "medium"}, {"q_11": 0}, {"q_11": _review_accepts([q])["q_11"]}
    )

    assert rejections == []
    assert accepted == [q]


def test_gate_rejects_missing_slot_tier():
    q = _mcq(11, difficulty="medium")
    accepted, rejections = _evaluate_mcq_gate(
        [q], {}, {"q_11": 0}, {"q_11": _review_accepts([q])["q_11"]}
    )

    assert accepted == []
    assert any("tier" in issue.lower() for issue in rejections[0]["issues"])


def test_gate_rejects_review_with_only_id_and_confidence():
    """The exact fail-open repro: defaults must not supply accept/none/medium."""
    q = _mcq(11, difficulty="medium")
    accepted, rejections = _evaluate_mcq_gate(
        [q],
        {"q_11": "medium"},
        {"q_11": 0},
        {"q_11": {"id": "q_11", "confidence": 0.9}},
    )

    assert accepted == []
    assert rejections[0]["stage"] == "content_review"
    assert any("rejected" in issue.lower() for issue in rejections[0]["issues"])


def test_review_schema_defaults_fail_closed():
    with pytest.raises(ValidationError):
        McqReviewItem(confidence=0.9)

    review = McqReviewItem(id="q_11", confidence=0.9)

    assert review.verdict == "reject"
    assert review.issue_type == "invalid"
    assert review.difficulty_vote == ""
    assert review.minimum_experience_years is None


def test_answer_schema_requires_id_and_defaults_to_no_answer():
    with pytest.raises(ValidationError):
        McqAnswerItem(selected_index=0)

    answer = McqAnswerItem(id="q_11")

    assert answer.selected_index == -1


def test_review_prompt_is_blind_to_requested_difficulty():
    captured: dict[str, str] = {}

    class FakeResult:
        model_used = "review-model"

        def to_dict(self):
            return {
                "reviews": [
                    {
                        "id": "q_11",
                        "verdict": "accept",
                        "issue_type": "none",
                        "difficulty_vote": "medium",
                        "minimum_experience_years": 1,
                        "confidence": 0.9,
                        "reason": "",
                    }
                ]
            }

    def fake_call_llm(prompt, **kwargs):
        captured["prompt"] = prompt
        return FakeResult()

    with patch.object(quiz_generator, "call_llm", side_effect=fake_call_llm):
        reviews = _review_mcqs_once(
            [_mcq(11, difficulty="medium")],
            "Cloud DevOps Engineer",
            "Runs cloud infrastructure.",
            ["Kubernetes"],
            ["review-model"],
            None,
        )

    prompt = captured["prompt"].lower()
    assert "requested difficulty:" not in prompt
    assert "assigned difficulty" not in prompt
    assert "judge the difficulty yourself" in prompt
    assert "shared mutable state" in prompt
    assert reviews["q_11"]["difficulty_vote"] == "medium"


def test_blind_pass_retries_after_a_total_miss():
    calls: list[list[str]] = []

    def fake_answer(mcqs, *args, **kwargs):
        calls.append([str(q.get("id")) for q in mcqs])
        if len(calls) == 1:
            return {}
        return {str(q.get("id")): 0 for q in mcqs}

    with patch.object(quiz_generator, "_answer_mcqs_once", side_effect=fake_answer):
        answers = _validate_mcqs_call(
            [_mcq(1), _mcq(2)], "Cloud DevOps Engineer", "app-retry", ["model"], None
        )

    assert len(calls) == 2
    assert answers == {"q_1": 0, "q_2": 0}


def test_review_pass_retries_after_a_total_miss():
    calls: list[list[str]] = []

    def fake_review(mcqs, *args, **kwargs):
        calls.append([str(q.get("id")) for q in mcqs])
        if len(calls) == 1:
            return {}
        return _review_accepts(mcqs)

    with patch.object(quiz_generator, "_review_mcqs_once", side_effect=fake_review):
        reviews = quiz_generator._review_mcqs_call(
            [_mcq(1), _mcq(2)],
            "Cloud DevOps Engineer",
            "Runs cloud infrastructure.",
            ["Kubernetes"],
            "app-review-retry",
            ["review-model"],
            None,
        )

    assert len(calls) == 2
    assert set(reviews) == {"q_1", "q_2"}


# ---------------------------------------------------------------------------
# Orchestration: rewrite and bank fallback
# ---------------------------------------------------------------------------

def _valid_coding(problem):
    assembled = dict(problem)
    assembled.setdefault("id", "code_1")
    assembled["difficulty"] = "easy" if assembled["id"] == "code_1" else "medium"
    assembled["points"] = 12 if assembled["id"] == "code_1" else 18
    assembled.setdefault("title", "Coding")
    assembled["starter_code"] = {}
    return True, "Validated", assembled


def _run_generation(rewrite_return):
    initial = [_mcq(index) for index in range(1, 19)]
    initial[15] = _mcq(
        16,
        difficulty="hard",
        question="Which command shows which process is listening on a TCP port?",
    )
    coding = [
        {"id": "code_1", "title": "One"},
        {"id": "code_2", "title": "Two"},
    ]
    rewritten = [
        _mcq(
            16,
            difficulty="hard",
            question=(
                "A service fails to start after a deployment and systemd reports "
                "status=203/EXEC. What is the most likely cause?"
            ),
            options=["Missing execute permission", "Wrong HTTP port", "DNS failure", "Expired TLS certificate"],
            explanation="status=203/EXEC means systemd could not execute the binary.",
        )
    ]

    calls = {"review": 0}

    def review_side_effect(mcqs, *args, **kwargs):
        calls["review"] += 1
        return _review_accepts(mcqs)

    with (
        patch.object(quiz_generator, "get_settings", return_value=_settings()),
        patch.object(quiz_generator, "_generate_mcqs_call", return_value=initial),
        patch.object(quiz_generator, "_validate_mcqs_call", side_effect=_blind_answers),
        patch.object(quiz_generator, "_review_mcqs_call", side_effect=review_side_effect),
        patch.object(quiz_generator, "_regenerate_mcq_slots_call", return_value=rewrite_return),
        patch.object(quiz_generator, "_generate_coding_call", return_value=coding),
        patch.object(quiz_generator, "validate_coding_problem", side_effect=_valid_coding),
    ):
        mcqs, final_coding, audit = generate_dynamic_assessment_parallel(
            role_title="Cloud DevOps Engineer",
            role_description="Runs cloud infrastructure.",
            skills_required=["AWS", "Kubernetes"],
            application_id="app-quality-gate",
            blueprint={"domain_counts": {"cloud": 15}, "core_cs": ["os", "net", "dsa"]},
            fallback_mcq_provider=lambda *args, **kwargs: (_bank_mcqs(), []),
            fallback_coding_provider=None,
        )

    return mcqs, final_coding, audit, calls


def test_rejected_slot_is_rewritten_and_kept():
    mcqs, _, audit, _ = _run_generation(
        [
            _mcq(
                16,
                difficulty="hard",
                question=(
                    "A service fails to start after a deployment and systemd reports "
                    "status=203/EXEC. What is the most likely cause?"
                ),
                options=["Missing execute permission", "Wrong HTTP port", "DNS failure", "Expired TLS certificate"],
                explanation="status=203/EXEC means systemd could not execute the binary.",
            )
        ]
    )

    q16 = next(q for q in mcqs if q["id"] == "q_16")
    assert "203/EXEC" in q16["question"]
    assert audit["llm_mcq_count"] == 18
    assert audit["bank_mcq_count"] == 0
    assert audit["mcq_quality_gate"]["initial_rejections"] == 1
    assert audit["mcq_quality_gate"]["revised_accepted"] == 1
    assert audit["mcq_quality_gate"]["bank_fallback_count"] == 0

    evidence = audit["mcq_quality_gate"]["questions"]
    initial_q16 = next(
        item for item in evidence if item["slot"] == "q_16" and item["pass"] == "initial"
    )
    assert initial_q16["accepted"] is False
    assert initial_q16["stage"] == "deterministic"
    assert initial_q16["blind_match"] is True
    assert initial_q16["review"]["verdict"] == "accept"
    rewritten_q16 = next(
        item for item in evidence if item["slot"] == "q_16" and item["pass"] == "rewrite"
    )
    assert rewritten_q16["accepted"] is True


def test_failed_rewrite_falls_back_only_for_the_rejected_slot():
    mcqs, _, audit, _ = _run_generation(None)

    assert len(mcqs) == 18
    assert audit["llm_mcq_count"] == 17
    assert audit["bank_mcq_count"] == 1
    assert audit["mcq_quality_gate"]["bank_fallback_count"] == 1
    assert audit["mcq_quality_gate"]["final_rejections"][0]["slot"] == "q_16"


# ---------------------------------------------------------------------------
# Coding constraints and format contract
# ---------------------------------------------------------------------------

def test_sorted_inputs_stay_sorted_in_boundary_generation():
    params = [{"name": "versions", "type": "list[int]"}]
    base_inputs = [[[1, 3, 5]]]
    constraints = ["1 <= versions.length <= 1000", "The versions array is sorted in non-decreasing order"]

    generated = generate_boundary_and_large_inputs(params, base_inputs, constraints)

    assert generated
    for variant in generated:
        values = variant[0]
        assert values == sorted(values), values


def test_sorted_output_clause_does_not_constrain_inputs():
    assert _declares_ordered_inputs(["Return the result in sorted order."]) is False
    assert _declares_ordered_inputs(["Both arrays are sorted in ascending order."]) is True


def test_constraint_validator_rejects_unsorted_and_empty_inputs():
    params = [{"name": "versions", "type": "list[int]"}]
    constraints = ["1 <= versions.length <= 10", "The versions array is sorted in non-decreasing order"]

    assert validate_case_against_constraints(params, [[3, 1, 2]], constraints)
    assert validate_case_against_constraints(params, [[]], constraints)


def test_code_1_between_bounds_reject_empty_and_oversized_inputs():
    """The served code_1 declared 1..100 logs but received [] and 250 logs."""
    params = [{"name": "logs", "type": "list[str]"}]
    constraints = [
        "logs list contains between 1 and 100 strings",
        "each log string has the format 'CONTAINER_NAME STATUS_CODE'",
    ]

    assert validate_case_against_constraints(params, [[]], constraints)
    assert validate_case_against_constraints(
        params, [["auth-service 200"] * 250], constraints
    )
    assert not validate_case_against_constraints(
        params, [["auth-service 200"] * 100], constraints
    )


def test_code_1_boundary_suite_skips_empty_and_caps_scale_at_declared_max():
    params = [{"name": "logs", "type": "list[str]"}]
    base_inputs = [[["auth-service 200", "auth-service 500", "payment-api 503"]]]
    constraints = [
        "logs list contains between 1 and 100 strings",
        "each log string has the format 'CONTAINER_NAME STATUS_CODE'",
    ]

    generated = generate_boundary_and_large_inputs(params, base_inputs, constraints)

    assert generated
    assert all(variant[0] for variant in generated), "empty hidden case produced"
    lengths = [len(variant[0]) for variant in generated]
    assert max(lengths) == 100
    assert 250 not in lengths


@pytest.mark.usefixtures("require_sandbox")
def test_code_1_validator_caps_hidden_scale_and_skips_empty():
    """End-to-end proof that hidden #101 is not empty and #104 is not 250 long."""
    problem = {
        "id": "code_1",
        "title": "Count Failing Container Probes",
        "description": (
            "Given container probe log lines in the format 'CONTAINER_NAME STATUS_CODE', "
            "return the number of lines whose status code is 400 or greater. If no line "
            "fails, return 0."
        ),
        "reference_solution": (
            "def count_failures(logs):\n"
            "    total = 0\n"
            "    for line in logs:\n"
            "        code = int(line.rsplit(' ', 1)[1])\n"
            "        if code >= 400:\n"
            "            total += 1\n"
            "    return total\n"
        ),
        "signature": {
            "function_name": "count_failures",
            "parameters": [{"name": "logs", "type": "list[str]"}],
            "return_type": "int",
        },
        "base_test_cases": [
            {"input": [["auth-service 200", "auth-service 500"]]},
            {"input": [["web-frontend 200"]]},
            {"input": [["db-proxy 500", "cache 503"]]},
        ],
        "constraints": [
            "logs list contains between 1 and 100 strings",
            "each log string has the format 'CONTAINER_NAME STATUS_CODE'",
            "STATUS_CODE is a valid integer between 100 and 599",
        ],
        "examples": [
            {
                "input": '["auth-service 200", "auth-service 500"]',
                "output": "1",
            }
        ],
    }

    is_valid, reason, assembled = validate_coding_problem(problem)

    assert is_valid is True, reason
    hidden_inputs = [case["input"][0] for case in assembled["hidden_test_cases"]]
    assert hidden_inputs
    assert min(len(logs) for logs in hidden_inputs) >= 1
    assert max(len(logs) for logs in hidden_inputs) == 100


def test_code_2_empty_parallel_list_case_is_rejected():
    params = [
        {"name": "primary", "type": "list[int]"},
        {"name": "failover", "type": "list[int]"},
        {"name": "target", "type": "int"},
    ]
    constraints = [
        "primary and failover lists each contain between 1 and 1000 integers",
        "both lists are sorted in ascending order",
    ]

    assert validate_case_against_constraints(params, [[], [1, 2], 5], constraints)
    assert validate_case_against_constraints(params, [[1, 2], [], 5], constraints)
    assert not validate_case_against_constraints(
        params, [[1, 2], [3, 4], 5], constraints
    )


def test_coding_problem_with_unsorted_base_case_is_rejected():
    problem = {
        "id": "code_2",
        "title": "Service Version Compatibility Check",
        "reference_solution": "def common(a, b):\n    return []\n",
        "signature": {
            "function_name": "common",
            "parameters": [
                {"name": "a", "type": "list[int]"},
                {"name": "b", "type": "list[int]"},
            ],
            "return_type": "list[int]",
        },
        "base_test_cases": [{"input": [[3, 1, 2], [1, 2, 3]]}],
        "constraints": [
            "1 <= a.length <= 1000",
            "Both arrays are sorted in non-decreasing order",
        ],
    }

    is_valid, reason, _ = validate_coding_problem(problem)

    assert is_valid is False
    assert "sorted" in reason.lower()


@pytest.mark.usefixtures("require_sandbox")
def test_coding_problem_with_zero_failure_sentinel_must_document_it():
    """The served code_1 returned "" on an all-healthy case without saying so."""
    problem = {
        "id": "code_1",
        "title": "Analyze Container Health Probes",
        "description": (
            "Given a list of container probe log lines in the format "
            "'CONTAINER_NAME STATUS_CODE', parse the logs and count how many times "
            "each container returned a failure status code (defined as any status "
            "code equal to or greater than 400). Return the name of the container "
            "with the highest failure count. If there is a tie in failure counts, "
            "return the container name that appears first lexicographically."
        ),
        "reference_solution": (
            "def most_failing(logs):\n"
            "    counts = {}\n"
            "    for line in logs:\n"
            "        name, code = line.rsplit(' ', 1)\n"
            "        if int(code) >= 400:\n"
            "            counts[name] = counts.get(name, 0) + 1\n"
            "    if not counts:\n"
            "        return ''\n"
            "    best = max(counts.values())\n"
            "    return min(name for name, count in counts.items() if count == best)\n"
        ),
        "signature": {
            "function_name": "most_failing",
            "parameters": [{"name": "logs", "type": "list[str]"}],
            "return_type": "str",
        },
        "base_test_cases": [
            {
                "input": [
                    [
                        "auth-service 200",
                        "auth-service 500",
                        "payment-api 503",
                        "payment-api 500",
                        "auth-service 504",
                    ]
                ]
            },
            {"input": [["web-frontend 200", "web-frontend 404", "web-frontend 200"]]},
            {"input": [["db-proxy 200", "db-proxy 201"]]},
        ],
        "constraints": [
            "logs list contains between 1 and 100 strings",
            "each log string has the format 'CONTAINER_NAME STATUS_CODE'",
            "STATUS_CODE is a valid integer between 100 and 599",
        ],
        "examples": [
            {
                "input": (
                    '["auth-service 200", "auth-service 500", "payment-api 503", '
                    '"payment-api 500", "auth-service 504"]'
                ),
                "output": '"auth-service"',
            },
            {
                "input": '["web-frontend 200", "web-frontend 404", "web-frontend 200"]',
                "output": '"web-frontend"',
            },
        ],
    }

    is_valid, reason, _ = validate_coding_problem(problem)

    assert is_valid is False
    assert "never states what is returned when no record qualifies" in reason
    assert "test case #3" in reason


def test_bracketed_description_must_match_examples():
    problem = {
        "description": (
            "Given a list of container diagnostic log strings in the format "
            "'[CONTAINER_ID] [STATUS]', where STATUS is either 'HEALTHY', "
            "'DEGRADED', or 'CRITICAL', count how many unique containers have "
            "experienced at least one 'CRITICAL' status."
        ),
        "examples": [
            {
                "input": '["container-a CRITICAL", "container-b HEALTHY", "container-a DEGRADED", "container-c CRITICAL"]',
                "output": "2",
            },
            {
                "input": '["db-service HEALTHY", "redis-cache DEGRADED"]',
                "output": "0",
            },
        ],
    }

    issue = _format_template_mismatch(problem)

    assert issue
    assert "not followed" in issue


def test_bracketed_description_accepts_matching_examples():
    problem = {
        "description": "Each input line is '[CONTAINER_ID] [STATUS]' and must be parsed.",
        "examples": [{"input": '["[pod-1] [CRITICAL]", "[pod-2] [HEALTHY]"]'}],
    }

    assert _format_template_mismatch(problem) is None


# ---------------------------------------------------------------------------
# Coding gate: no-op credit and positive/negative coverage
# ---------------------------------------------------------------------------

def test_coding_default_classification_is_exact():
    """Only the type's real placeholder counts as default.

    A whitespace-only string is a legitimate non-default answer; treating it as
    ``""`` would make a correct solution look like a no-op and zero its credit.
    """
    assert coding_expected_is_default("", "str") is True
    assert coding_expected_is_default(" ", "str") is False
    assert coding_expected_is_default("no match", "str") is False
    assert coding_expected_is_default(0, "int") is True
    assert coding_expected_is_default(False, "bool") is True
    assert coding_expected_is_default([], "list[int]") is True
    assert coding_expected_is_default([0], "list[int]") is False


def _fake_reference_run(value_fn):
    def _run(code, inputs, **kwargs):
        return {
            "ok": True,
            "has_callable": True,
            "num_params": 1,
            "results": [
                {
                    "ok": True,
                    "value": value_fn(inp),
                    "normalized_input": inp,
                }
                for inp in inputs
            ],
        }

    return _run


def _fake_submission_run(default_value):
    """Mimics the runner: reference passes, stubs/starters only pass defaults."""

    def _run(language, code, cases, signature=None):
        if "return sum(" in code:
            passed_flags = [True] * len(cases)
        else:
            passed_flags = [
                case.get("expected") == default_value for case in cases
            ]
        results = [
            {
                "id": case.get("id"),
                "passed": passed,
                "expected": case.get("expected"),
                "actual": default_value if passed else None,
            }
            for case, passed in zip(cases, passed_flags)
        ]
        return {
            "language": language,
            "passed_count": sum(passed_flags),
            "total_count": len(cases),
            "all_passed": bool(cases) and all(passed_flags),
            "results": results,
        }

    return _run


def test_coding_gate_rejects_starter_that_passes_one_public_case():
    """A candidate can submit the served starter unchanged; it must earn nothing.

    The previous gate only checked the constant stub against hidden cases, so a
    starter returning the default value could pass a public case and still be
    accepted. Any starter pass is free credit and must reject the problem.
    """
    problem = {
        "id": "code_1",
        "title": "Count Selected Values",
        "description": (
            "Given a list of integers, return the sum of the values. "
            "The list always contains at least one value."
        ),
        "reference_solution": "def total(nums):\n    return sum(nums)\n",
        "signature": {
            "function_name": "total",
            "parameters": [{"name": "nums", "type": "list[int]"}],
            "return_type": "int",
        },
        "base_test_cases": [
            {"input": [[1, 2]]},
            {"input": [[0]]},
            {"input": [[2, 3]]},
        ],
        "constraints": ["1 <= nums.length <= 10"],
    }

    starter = {
        "python": "def total(nums):\n    return 0\n",
        "javascript": "function total(nums) { throw new Error('Not implemented'); }",
        "java": "class Solution { public int total(int[] nums) { throw new UnsupportedOperationException(); } }",
        "cpp": "int total(vector<int>& nums) { throw \"Not implemented\"; }",
        "c": "int total(int* nums, int numsSize) { abort(); }",
    }

    with (
        patch.object(
            quiz_generator,
            "run_reference_solution",
            side_effect=_fake_reference_run(lambda inp: sum(inp[0])),
        ),
        patch.object(
            quiz_generator,
            "execute_code_submission",
            side_effect=_fake_submission_run(0),
        ),
        patch.object(quiz_generator, "generate_starter_code", return_value=starter),
    ):
        is_valid, reason, assembled = validate_coding_problem(problem)

    assert is_valid is False
    assert "starter" in reason.lower()
    assert assembled == {}


def test_coding_gate_rejects_suite_without_a_negative_case():
    """Both outcomes must be exercised, not just a run of non-default answers."""
    problem = {
        "id": "code_1",
        "title": "Add One",
        "description": (
            "Given a non-empty list of positive integers, return their sum plus one."
        ),
        "reference_solution": "def add_one(nums):\n    return sum(nums) + 1\n",
        "signature": {
            "function_name": "add_one",
            "parameters": [{"name": "nums", "type": "list[int]"}],
            "return_type": "int",
        },
        "base_test_cases": [
            {"input": [[1, 2]]},
            {"input": [[2, 3]]},
            {"input": [[4, 5]]},
        ],
        "constraints": ["1 <= nums.length <= 10", "1 <= nums[i] <= 100"],
    }

    with (
        patch.object(
            quiz_generator,
            "run_reference_solution",
            side_effect=_fake_reference_run(lambda inp: sum(inp[0]) + 1),
        ),
        patch.object(
            quiz_generator,
            "execute_code_submission",
            side_effect=_fake_submission_run(0),
        ),
    ):
        is_valid, reason, assembled = validate_coding_problem(problem)

    assert is_valid is False
    assert "negative" in reason.lower()
    assert assembled == {}

"""Tests for Round 3 question selection: a shared bank, drawn once per application."""

from unittest.mock import MagicMock, patch

from backend.routers.round3 import (
    HR_QUESTION_BANK,
    ROUND3_SCORED_CATEGORIES,
    get_hr_questions,
    load_round3_questions,
    select_round3_questions,
)

ROLE_A = "11111111-1111-1111-1111-111111111111"
ROLE_B = "22222222-2222-2222-2222-222222222222"


def _rows(category: str, count: int, role_id=None, prefix=None):
    prefix = prefix or category[0]
    return [
        {
            "id": f"{prefix}{i}",
            "category": category,
            "prompt": f"{category} question {i}",
            "default_duration_sec": 90,
            "order_index": i,
            "is_active": True,
            "role_id": role_id,
        }
        for i in range(count)
    ]


def _full_bank_rows(role_id=None):
    rows = []
    for category in ROUND3_SCORED_CATEGORIES:
        rows.extend(_rows(category, 10, role_id=role_id))
    rows.extend(_rows("practice", 1, role_id=role_id, prefix="p"))
    return rows


def test_bank_holds_at_least_fifty_scored_questions():
    scored = [
        q for q in HR_QUESTION_BANK["intro"] + HR_QUESTION_BANK["behavioral"]
        + HR_QUESTION_BANK["situational"] + HR_QUESTION_BANK["culture"]
        + HR_QUESTION_BANK["goals"]
    ]
    assert len(scored) >= 50
    for category in ROUND3_SCORED_CATEGORIES:
        assert len(HR_QUESTION_BANK[category]) >= 10
    ids = [q["id"] for qs in HR_QUESTION_BANK.values() for q in qs]
    assert len(ids) == len(set(ids))


def test_selection_shape_is_one_practice_plus_one_per_category():
    questions = select_round3_questions(application_id="app-1", job_role_id=ROLE_A)

    assert len(questions) == 6
    assert questions[0]["id"] == "q0"
    assert questions[0]["is_practice"] is True
    assert [q["category"] for q in questions[1:]] == list(ROUND3_SCORED_CATEGORIES)
    assert [q["order_index"] for q in questions] == [0, 1, 2, 3, 4, 5]
    ids = [q["id"] for q in questions]
    assert len(ids) == len(set(ids))
    assert all(q["prompt"] for q in questions)


def test_applicants_to_the_same_role_get_different_questions():
    first = select_round3_questions(application_id="app-1", job_role_id=ROLE_A)
    second = select_round3_questions(application_id="app-2", job_role_id=ROLE_A)

    assert [q["id"] for q in first] != [q["id"] for q in second]


def test_many_applications_are_not_pinned_to_one_set():
    seen = {
        tuple(
            q["id"]
            for q in select_round3_questions(
                application_id=f"app-{i}", job_role_id=ROLE_A
            )
        )
        for i in range(20)
    }
    assert len(seen) > 1


def test_role_seeded_fallback_is_not_pinned_to_one_set():
    seen = {
        tuple(q["id"] for q in select_round3_questions(job_role_id=f"role-{i}"))
        for i in range(20)
    }
    assert len(seen) > 1


def test_selection_is_deterministic_for_the_same_seed():
    first = select_round3_questions(application_id="app-9")
    second = select_round3_questions(application_id="app-9")
    assert first == second


def test_role_scoped_rows_win_over_shared_rows():
    rows = _rows("intro", 3) + _rows("intro", 1, role_id=ROLE_A, prefix="scoped")
    for category in ROUND3_SCORED_CATEGORIES[1:]:
        rows.extend(_rows(category, 2))

    questions = select_round3_questions(job_role_id=ROLE_A, db_rows=rows)
    intro = next(q for q in questions if q["category"] == "intro")
    assert intro["id"] == "scoped0"


def test_other_roles_questions_are_never_served():
    rows = _rows("goals", 1, role_id=ROLE_A, prefix="a")
    rows += _rows("goals", 2, role_id=ROLE_B, prefix="b")

    questions = select_round3_questions(job_role_id=ROLE_B, db_rows=rows)
    goals = next(q for q in questions if q["category"] == "goals")
    assert goals["id"] == "b0"


def test_role_scoped_rows_are_hidden_when_the_role_is_unknown():
    rows = _rows("goals", 1, role_id=ROLE_A, prefix="a")
    questions = select_round3_questions(application_id="app-1", db_rows=rows)

    goals = next(q for q in questions if q["category"] == "goals")
    assert goals["id"] != "a0"


def test_missing_category_falls_back_to_the_built_in_bank():
    questions = select_round3_questions(job_role_id=ROLE_A, db_rows=_rows("intro", 2))

    intro = next(q for q in questions if q["category"] == "intro")
    assert intro["id"].startswith("i")
    assert len(questions) == 6


def test_full_db_bank_still_serves_exactly_five_scored_questions():
    """A 51-row bank must not leak into the interview: five scored, one practice."""
    questions = select_round3_questions(job_role_id=ROLE_A, db_rows=_full_bank_rows())
    assert len(questions) == 6
    assert sum(1 for q in questions if not q["is_practice"]) == 5


def test_load_round3_questions_reads_the_db_bank_but_returns_six():
    rows = _full_bank_rows()

    def table(name):
        handle = MagicMock()
        if name == "hr_questions":
            handle.select.return_value.eq.return_value.or_.return_value.execute.return_value.data = rows
            handle.select.return_value.eq.return_value.execute.return_value.data = rows
        elif name == "applications":
            handle.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
                {
                    "id": "app-1",
                    "candidate_id": "candidate-1",
                    "current_stage": "Interview",
                    "decision_status": "Shortlisted",
                    "job_role_id": ROLE_A,
                }
            ]
        return handle

    supabase = MagicMock()
    supabase.table.side_effect = table

    questions = load_round3_questions(supabase, "app-1")

    assert len(questions) == 6
    assert questions[0]["category"] == "practice"
    assert [q["category"] for q in questions[1:]] == list(ROUND3_SCORED_CATEGORIES)


def test_questions_endpoint_falls_back_when_supabase_is_unavailable():
    user = {"id": "candidate-1", "role": "candidate"}
    supabase = MagicMock()
    supabase.table.side_effect = Exception("DB offline")

    with patch("backend.routers.round3.get_supabase", return_value=supabase), patch(
        "backend.routers.round3._require_application_access",
        return_value={
            "id": "app-1",
            "candidate_id": "candidate-1",
            "current_stage": "Interview",
            "decision_status": "Shortlisted",
            "job_role_id": ROLE_A,
        },
    ):
        questions = get_hr_questions(application_id="app-1", user=user)

    assert len(questions) == 6
    assert questions[0]["is_practice"] is True


def test_endpoint_and_submission_agree_on_the_required_set():
    """Submission must require the questions that were actually served."""
    user = {"id": "candidate-1", "role": "candidate"}
    rows = _full_bank_rows()

    def table(name):
        handle = MagicMock()
        if name == "hr_questions":
            handle.select.return_value.eq.return_value.or_.return_value.execute.return_value.data = rows
            handle.select.return_value.eq.return_value.execute.return_value.data = rows
        elif name == "applications":
            handle.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
                {
                    "id": "app-1",
                    "candidate_id": "candidate-1",
                    "current_stage": "Interview",
                    "decision_status": "Shortlisted",
                    "job_role_id": ROLE_A,
                }
            ]
        return handle

    supabase = MagicMock()
    supabase.table.side_effect = table

    with patch("backend.routers.round3.get_supabase", return_value=supabase):
        served = get_hr_questions(role_id=ROLE_A, application_id="app-1", user=user)
        required = load_round3_questions(supabase, "app-1", role_id=ROLE_A)

    assert [q["id"] for q in served] == [q["id"] for q in required]

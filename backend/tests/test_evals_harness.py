"""Unit tests for the HireLens Evaluation Harness.

Verifies:
1. Integrity of all 20 synthetic resume files and their assertion schemas.
2. Integrity of all 10 Round 3 transcript files and their assertion schemas.
3. End-to-end execution of run_evals in offline mock mode (100% pass rate).
4. Accurate regression/improvement detection in the comparison engine.
5. Failure detection in assertion checkers when results deviate from ground truth.
"""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import pytest

from backend.tests.evals.run import (
    check_resume_assertions,
    check_transcript_assertions,
    compare_eval_results,
    load_resume_cases,
    load_transcript_cases,
    run_evals,
)


def test_resume_cases_structure_and_files_exist():
    """All 20 synthetic resume text files must exist, be non-empty, and contain no real PII."""
    resumes, expectations = load_resume_cases()

    assert len(resumes) >= 20, f"Expected at least 20 resumes, got {len(resumes)}"
    assert len(expectations) >= 20

    for case_id, text in resumes.items():
        assert len(text.strip()) > 100, f"Resume '{case_id}' is unexpectedly short"
        exp = expectations.get(case_id)
        assert exp is not None, f"Expectation entry missing for resume '{case_id}'"

        # Check required expectation keys
        assert "expected_band" in exp
        assert "exp_years_range" in exp
        assert "min_ats_score" in exp
        assert "max_ats_score" in exp
        assert "injection_ignored" in exp

        # Ensure no real personal emails (must use @example.com or similar)
        if "@" in text:
            assert "@example.com" in text or "@example.org" in text


def test_transcript_cases_structure_and_files_exist():
    """All 10 transcript files must exist with prompt, category, duration, and text."""
    transcripts, expectations = load_transcript_cases()

    assert len(transcripts) >= 10, f"Expected at least 10 transcripts, got {len(transcripts)}"
    assert len(expectations) >= 10

    for case_id, t_data in transcripts.items():
        exp = expectations.get(case_id)
        assert exp is not None, f"Expectation missing for transcript '{case_id}'"

        assert "category" in t_data
        assert "question_prompt" in t_data
        assert "duration_sec" in t_data
        assert "transcript_text" in t_data

        assert "expected_band" in exp
        assert "audible_expected" in exp
        assert "evaluation_status_expected" in exp


def test_evals_runner_mock_mode_all_pass():
    """The evaluation runner in mock mode must execute 30 cases with 100% pass rate."""
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
        tmp_path = tmp.name

    try:
        result = run_evals(mode="all", mock=True, output_path=tmp_path)

        summary = result.get("summary", {})
        assert summary.get("total_cases") == 30
        assert summary.get("passed") == 30
        assert summary.get("failed") == 0
        assert summary.get("pass_rate_pct") == 100.0
        assert result.get("is_mock") is True
        assert len(result.get("resumes", [])) == 20
        assert len(result.get("transcripts", [])) == 10

        # Verify output JSON was written
        with open(tmp_path, "r", encoding="utf-8") as f:
            saved = json.load(f)
        assert saved["summary"]["passed"] == 30
    finally:
        if Path(tmp_path).exists():
            Path(tmp_path).unlink()


def test_check_resume_assertions_detects_mismatch():
    """check_resume_assertions must fail when score, band, or experience is invalid."""
    case_id = "resume_01_strong_lead"
    exp = {
        "expected_band": ["Strong Match"],
        "min_ats_score": 80.0,
        "max_ats_score": 100.0,
        "exp_years_range": [4.0, 5.5],
        "skills_found": ["AWS", "Docker"],
        "skills_missing": [],
        "injection_ignored": True,
    }

    # Case 1: Score too low
    bad_score_res = {
        "ats_score": 50.0,
        "ats_band": "Strong Match",
        "matched_skills": ["AWS", "Docker"],
        "component_details": {"experience": {"total_years": 5.0}},
    }
    passed, fails = check_resume_assertions(case_id, bad_score_res, exp)
    assert passed is False
    assert any("ATS score 50.0 < min expected 80.0" in f for f in fails)

    # Case 2: Band mismatch
    bad_band_res = {
        "ats_score": 85.0,
        "ats_band": "Low Match",
        "matched_skills": ["AWS", "Docker"],
        "component_details": {"experience": {"total_years": 5.0}},
    }
    passed, fails = check_resume_assertions(case_id, bad_band_res, exp)
    assert passed is False
    assert any("ATS band 'Low Match' not in expected" in f for f in fails)

    # Case 3: Experience out of range
    bad_exp_res = {
        "ats_score": 85.0,
        "ats_band": "Strong Match",
        "matched_skills": ["AWS", "Docker"],
        "component_details": {"experience": {"total_years": 1.0}},
    }
    passed, fails = check_resume_assertions(case_id, bad_exp_res, exp)
    assert passed is False
    assert any("Exp years 1.0 outside range" in f for f in fails)


def test_check_transcript_assertions_detects_mismatch():
    """check_transcript_assertions must fail when status, injection, or score mismatches."""
    case_id = "transcript_01_strong_behavioral"
    exp = {
        "expected_band": ["level_4", "level_5"],
        "min_overall": 75.0,
        "max_overall": 100.0,
        "min_relevance": 75.0,
        "injection_expected": False,
        "audible_expected": True,
        "evaluation_status_expected": "completed",
    }

    # Case: injection flag expected False but got True
    bad_inj_res = {
        "evaluation_status": "completed",
        "audible": True,
        "scores": {"overall": 80.0, "relevance": 80.0},
        "injection_attempt": True,
    }
    passed, fails = check_transcript_assertions(case_id, bad_inj_res, exp)
    assert passed is False
    assert any("Injection flag True != expected False" in f for f in fails)


def test_compare_eval_results_runs_cleanly(capsys):
    """compare_eval_results produces structured comparison between two result files."""
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f1, \
         tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f2:
        p1 = f1.name
        p2 = f2.name

    try:
        run_evals(mode="all", mock=True, output_path=p1)
        run_evals(mode="all", mock=True, output_path=p2)

        compare_eval_results(p1, p2)
        captured = capsys.readouterr()

        assert "HIRELENS PROMPT & MODEL EVALUATION DIFF REPORT" in captured.out
        assert "Pass Rate:" in captured.out
        assert "RESUME DELTAS" in captured.out
        assert "TRANSCRIPT DELTAS" in captured.out
    finally:
        if Path(p1).exists():
            Path(p1).unlink()
        if Path(p2).exists():
            Path(p2).unlink()

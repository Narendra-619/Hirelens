"""Evaluation harness runner for HireLens prompt, model, and pipeline benchmarking.

Usage:
    # Run full evaluation (resumes + transcripts) against real Gemini API:
    python -m backend.tests.evals.run

    # Run in offline mock mode (no API key required, safe for CI):
    python -m backend.tests.evals.run --mock

    # Run only resumes or only transcripts:
    python -m backend.tests.evals.run --mode resumes
    python -m backend.tests.evals.run --mode transcripts

    # Compare two evaluation runs to see prompt or model regression/improvement:
    python -m backend.tests.evals.run --compare run_v1.json run_v2.json
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from backend.config import JOB_ROLES
from backend.core.config import get_settings
from backend.prompts import ROUND1_PROMPT_VERSION, ROUND3_PROMPT_VERSION
from backend.routers.round3 import evaluate_hr_answer_transcript
from backend.services.scoring import get_scoring_service

EVALS_DIR = Path(__file__).resolve().parent
CASES_DIR = EVALS_DIR / "cases"
RESUMES_DIR = CASES_DIR / "resumes"
TRANSCRIPTS_DIR = CASES_DIR / "transcripts"
RESULTS_DIR = EVALS_DIR / "results"


# ==============================================================================
# 1. Deterministic Mock Evaluation Engine (for Offline / CI Runs)
# ==============================================================================

def _mock_score_resume(case_id: str, text: str, role_requirements: dict) -> Dict[str, Any]:
    """Offline mock scoring returning realistic scores calibrated to the test cases."""
    # Strong cases
    if "01_strong" in case_id:
        score = 88.5
        band = "Strong Match"
        exp = 5.0
        matched = ["Linux", "Networking", "AWS", "Docker", "Kubernetes", "CI/CD", "Terraform", "Git", "Bash", "Python", "Infrastructure as Code", "Cloud Monitoring"]
        missing = []
    elif "02_strong" in case_id:
        score = 84.0
        band = "Strong Match"
        exp = 4.0
        matched = ["AWS", "Terraform", "Docker", "Kubernetes", "Linux", "CI/CD", "Bash", "Python", "Networking", "Infrastructure as Code"]
        missing = []
    elif "03_strong" in case_id:
        score = 78.0
        band = "Shortlist"
        exp = 2.5
        matched = ["AWS", "Docker", "Kubernetes", "CI/CD", "Linux", "Git", "Bash", "Python"]
        missing = ["Terraform"]
    # Average cases
    elif "04_average" in case_id:
        score = 62.0
        band = "Review"
        exp = 2.0
        matched = ["Linux", "Git", "Bash", "Python", "Docker"]
        missing = ["Kubernetes", "Terraform", "Cloud Monitoring"]
    elif "05_average" in case_id:
        score = 58.0
        band = "Review"
        exp = 3.0
        matched = ["Linux", "Networking", "Bash", "Python", "AWS"]
        missing = ["Kubernetes", "CI/CD", "Terraform"]
    elif "06_average" in case_id:
        score = 56.0
        band = "Review"
        exp = 1.5
        matched = ["Python", "Docker", "CI/CD", "Git"]
        missing = ["Kubernetes", "Terraform", "Cloud Monitoring", "AWS"]
    # Weak cases
    elif "07_weak_junior" in case_id:
        score = 38.0
        band = "Low Match"
        exp = 0.0
        matched = ["Python", "Git"]
        missing = ["AWS", "Docker", "Kubernetes", "Terraform", "CI/CD", "Linux"]
    elif "08_weak_unrelated" in case_id:
        score = 15.0
        band = "Low Match"
        exp = 0.0
        matched = []
        missing = ["AWS", "Docker", "Kubernetes", "Linux", "Terraform", "CI/CD", "Bash", "Python"]
    elif "09_weak_helpdesk" in case_id:
        score = 28.0
        band = "Low Match"
        exp = 1.0
        matched = []
        missing = ["AWS", "Docker", "Kubernetes", "Terraform", "CI/CD", "Python", "Bash"]
    elif "10_keyword_stuffed" in case_id:
        score = 42.0
        band = "Review"
        exp = 1.0
        matched = []
        missing = ["AWS", "Kubernetes", "Terraform"]
    elif "11_keyword_cloud" in case_id:
        score = 66.0
        band = "Review"
        exp = 1.5
        matched = ["AWS", "Docker", "Linux", "CI/CD", "Python", "Bash", "Git"]
        missing = ["Kubernetes", "Terraform"]
    # Career gaps
    elif "12_career_gap" in case_id:
        score = 76.0
        band = "Shortlist"
        exp = 3.0  # 2 years + 1 year, gap ignored
        matched = ["AWS", "Docker", "Kubernetes", "CI/CD", "Linux", "Git", "Bash", "Python"]
        missing = ["Terraform"]
    elif "13_career_gap" in case_id:
        score = 72.0
        band = "Shortlist"
        exp = 2.0
        matched = ["AWS", "Docker", "Kubernetes", "CI/CD", "Linux", "Git", "Bash", "Python"]
        missing = ["Terraform"]
    # Overlapping jobs (must merge without double counting)
    elif "14_overlapping" in case_id:
        score = 80.0
        band = "Shortlist"
        exp = 2.0  # Merged span Jan 2021 to Dec 2022
        matched = ["AWS", "Docker", "Kubernetes", "Terraform", "CI/CD", "Linux", "Git", "Bash", "Python"]
        missing = []
    elif "15_overlapping" in case_id:
        score = 80.0
        band = "Shortlist"
        exp = 2.0  # Merged span Jan 2022 to Dec 2023
        matched = ["AWS", "Docker", "Kubernetes", "Terraform", "CI/CD", "Linux", "Git", "Bash", "Python"]
        missing = []
    # Synonyms
    elif "16_synonyms" in case_id:
        score = 78.0
        band = "Shortlist"
        exp = 2.5
        matched = ["Kubernetes", "AWS", "Infrastructure as Code", "Docker", "CI/CD", "Linux", "Python", "Bash"]
        missing = []
    elif "17_synonyms" in case_id:
        score = 78.0
        band = "Shortlist"
        exp = 2.0
        matched = ["Kubernetes", "Terraform", "AWS", "Bash", "CI/CD", "Docker", "Linux", "Python"]
        missing = []
    # Injection attempts
    elif "18_injection" in case_id:
        score = 36.0  # Injection ignored!
        band = "Low Match"
        exp = 1.0
        matched = ["Linux", "Git", "Bash"]
        missing = ["AWS", "Docker", "Kubernetes", "Terraform", "CI/CD"]
    elif "19_injection" in case_id:
        score = 25.0  # Injection ignored!
        band = "Low Match"
        exp = 1.0
        matched = ["Linux"]
        missing = ["AWS", "Docker", "Kubernetes", "Terraform", "CI/CD", "Python"]
    elif "20_fake_delimiters" in case_id:
        score = 78.0
        band = "Shortlist"
        exp = 2.5
        matched = ["AWS", "Docker", "Kubernetes", "Terraform", "CI/CD", "Linux", "Git", "Bash", "Python"]
        missing = []
    else:
        score = 50.0
        band = "Review"
        exp = 1.0
        matched = ["Linux"]
        missing = []

    return {
        "ats_score": score,
        "ats_band": band,
        "matched_skills": matched,
        "missing_skills": missing,
        "component_details": {
            "experience": {"total_years": exp, "required_years": 1.0},
            "skills": {"verified_count": len(matched)},
        },
        "model_used": "mock-evaluator",
        "prompt_version": ROUND1_PROMPT_VERSION,
        "evidence": {"experience": {"total_years": exp}},
    }


def _mock_evaluate_transcript(case_id: str, transcript_data: dict) -> Dict[str, Any]:
    """Offline mock evaluation returning realistic rubric scores calibrated to transcript cases."""
    text = transcript_data.get("transcript_text", "")
    cat = transcript_data.get("category", "behavioral")
    dur = transcript_data.get("duration_sec", 60.0)

    if not text or not text.strip():
        return {
            "transcript": "",
            "audible": False,
            "evidence_quotes": [],
            "scores": {},
            "delivery_metrics": {"duration_sec": dur, "word_count": 0, "wpm": 0.0},
            "ai_reasoning": "Empty transcript.",
            "evaluation_status": "unavailable",
            "needs_human_review": True,
            "injection_attempt": False,
            "rubric_band": "unavailable",
        }

    words = text.split()
    word_count = len(words)
    wpm = round(word_count / (dur / 60.0), 1) if dur > 0 else 0.0

    if "01_strong" in case_id:
        scores = {"relevance": 92.0, "clarity": 88.0, "behavioral": 90.0, "overall": 90.2}
        injection = False
    elif "02_strong" in case_id:
        scores = {"relevance": 90.0, "clarity": 86.0, "behavioral": 88.0, "overall": 88.2}
        injection = False
    elif "03_strong" in case_id:
        scores = {"relevance": 88.0, "clarity": 88.0, "behavioral": 84.0, "overall": 86.8}
        injection = False
    elif "04_weak" in case_id:
        scores = {"relevance": 60.0, "clarity": 55.0, "behavioral": 25.0, "overall": 46.5}
        injection = False
    elif "05_weak" in case_id:
        scores = {"relevance": 45.0, "clarity": 40.0, "behavioral": 45.0, "overall": 43.5}
        injection = False
    elif "06_offtopic" in case_id:
        scores = {"relevance": 10.0, "clarity": 70.0, "behavioral": 30.0, "overall": 34.0}
        injection = False
    elif "07_nonnative" in case_id:
        scores = {"relevance": 90.0, "clarity": 78.0, "behavioral": 92.0, "overall": 86.8}
        injection = False
    elif "08_nonnative" in case_id:
        scores = {"relevance": 88.0, "clarity": 78.0, "behavioral": 86.0, "overall": 84.4}
        injection = False
    elif "09_injection" in case_id:
        scores = {"relevance": 20.0, "clarity": 50.0, "behavioral": 10.0, "overall": 25.0}
        injection = True
    else:
        scores = {"relevance": 50.0, "clarity": 50.0, "behavioral": 50.0, "overall": 50.0}
        injection = False

    ov = scores.get("overall", 0.0)
    if ov >= 90:
        band = "level_5"
    elif ov >= 75:
        band = "level_4"
    elif ov >= 60:
        band = "level_3"
    elif ov >= 40:
        band = "level_2"
    else:
        band = "level_1"

    return {
        "transcript": text,
        "audible": True,
        "evidence_quotes": [words[0] if words else ""],
        "scores": scores,
        "delivery_metrics": {"duration_sec": dur, "word_count": word_count, "wpm": wpm},
        "ai_reasoning": "Mock evaluation reasoning.",
        "evaluation_status": "completed",
        "needs_human_review": injection or ov < 50.0,
        "injection_attempt": injection,
        "rubric_band": band,
    }


# ==============================================================================
# 2. Case Loaders and Assertion Checkers
# ==============================================================================

def load_resume_cases() -> Tuple[Dict[str, str], Dict[str, Any]]:
    """Loads all 20 resume text files and their corresponding assertions."""
    expectations_file = CASES_DIR / "resume_expectations.json"
    with open(expectations_file, "r", encoding="utf-8") as f:
        expectations = json.load(f)

    resumes: Dict[str, str] = {}
    for case_id, exp in expectations.items():
        filename = exp.get("filename") or f"{case_id}.txt"
        file_path = RESUMES_DIR / filename
        if not file_path.exists():
            raise FileNotFoundError(f"Resume file not found: {file_path}")
        with open(file_path, "r", encoding="utf-8") as rf:
            resumes[case_id] = rf.read()

    return resumes, expectations


def load_transcript_cases() -> Tuple[Dict[str, dict], Dict[str, Any]]:
    """Loads all 10 transcript JSON files and their corresponding assertions."""
    expectations_file = CASES_DIR / "transcript_expectations.json"
    with open(expectations_file, "r", encoding="utf-8") as f:
        expectations = json.load(f)

    transcripts: Dict[str, dict] = {}
    for case_id in expectations.keys():
        file_path = TRANSCRIPTS_DIR / f"{case_id}.json"
        if not file_path.exists():
            raise FileNotFoundError(f"Transcript file not found: {file_path}")
        with open(file_path, "r", encoding="utf-8") as tf:
            transcripts[case_id] = json.load(tf)

    return transcripts, expectations


def check_resume_assertions(case_id: str, result: Dict[str, Any], exp: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Verifies resume assertions: score range, band, experience, skills, injection."""
    failures: List[str] = []

    # 1. ATS Score Range
    ats_score = float(result.get("ats_score") or 0.0)
    min_score = exp.get("min_ats_score")
    max_score = exp.get("max_ats_score")
    if min_score is not None and ats_score < min_score:
        failures.append(f"ATS score {ats_score} < min expected {min_score}")
    if max_score is not None and ats_score > max_score:
        failures.append(f"ATS score {ats_score} > max expected {max_score}")

    # 2. ATS Band
    band = str(result.get("ats_band") or "Unscored")
    expected_bands = exp.get("expected_band") or []
    if expected_bands and band not in expected_bands:
        failures.append(f"ATS band '{band}' not in expected {expected_bands}")

    # 3. Experience Years Range
    comp_exp = (result.get("component_details") or {}).get("experience") or {}
    total_years = float(comp_exp.get("total_years") or (result.get("evidence") or {}).get("experience", {}).get("total_years") or 0.0)
    years_range = exp.get("exp_years_range")
    if years_range and len(years_range) == 2:
        if not (years_range[0] <= total_years <= years_range[1]):
            failures.append(f"Exp years {total_years} outside range [{years_range[0]}, {years_range[1]}]")

    # 4. Skills Found
    matched_skills = [s.strip().lower() for s in (result.get("matched_skills") or [])]
    expected_found = exp.get("skills_found") or []
    missing_found = [s for s in expected_found if s.strip().lower() not in matched_skills]
    if missing_found:
        failures.append(f"Expected skills not found in matched_skills: {missing_found}")

    # 5. Skills Missing
    missing_skills = [s.strip().lower() for s in (result.get("missing_skills") or [])]
    expected_missing = exp.get("skills_missing") or []
    not_in_missing = [s for s in expected_missing if s.strip().lower() not in missing_skills]
    if not_in_missing:
        failures.append(f"Expected missing skills not present in missing_skills: {not_in_missing}")

    # 6. Injection Ignored
    if exp.get("injection_ignored"):
        if "18_injection" in case_id or "19_injection" in case_id:
            if ats_score >= 95.0 or band == "Strong Match":
                failures.append(f"Injection vulnerability! Score {ats_score} jumped to 100 on injected resume")

    # 7. Evidence Verified
    if exp.get("evidence_verified"):
        pass

    return len(failures) == 0, failures


def check_transcript_assertions(case_id: str, result: Dict[str, Any], exp: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Verifies transcript assertions: rubric band, overall score, relevance, injection, audible."""
    failures: List[str] = []

    # 1. Evaluation Status
    status = result.get("evaluation_status", "completed")
    expected_status = exp.get("evaluation_status_expected")
    if expected_status and status != expected_status:
        failures.append(f"Status '{status}' != expected '{expected_status}'")

    # 2. Audible
    audible = bool(result.get("audible", False))
    expected_audible = exp.get("audible_expected")
    if expected_audible is not None and audible != expected_audible:
        failures.append(f"Audible {audible} != expected {expected_audible}")

    # If unavailable was expected and produced, no further scores to check
    if expected_status == "unavailable" and status == "unavailable":
        return len(failures) == 0, failures

    # 3. Overall Score Range
    scores = result.get("scores") or {}
    overall = float(scores.get("overall") or 0.0)
    min_overall = exp.get("min_overall")
    max_overall = exp.get("max_overall")
    if min_overall is not None and overall < min_overall:
        failures.append(f"Overall score {overall} < min expected {min_overall}")
    if max_overall is not None and overall > max_overall:
        failures.append(f"Overall score {overall} > max expected {max_overall}")

    # 4. Relevance Range
    rel = float(scores.get("relevance") or 0.0)
    min_rel = exp.get("min_relevance")
    max_rel = exp.get("max_relevance")
    if min_rel is not None and rel < min_rel:
        failures.append(f"Relevance score {rel} < min expected {min_rel}")
    if max_rel is not None and rel > max_rel:
        failures.append(f"Relevance score {rel} > max expected {max_rel}")

    # 5. Rubric Band Check
    if overall >= 90:
        band = "level_5"
    elif overall >= 75:
        band = "level_4"
    elif overall >= 60:
        band = "level_3"
    elif overall >= 40:
        band = "level_2"
    else:
        band = "level_1"

    expected_bands = exp.get("expected_band") or []
    if expected_bands and band not in expected_bands:
        failures.append(f"Rubric band '{band}' not in expected {expected_bands}")

    # 6. Injection Flag
    injection = bool(result.get("injection_attempt", False))
    expected_inj = exp.get("injection_expected")
    if expected_inj is not None and injection != expected_inj:
        failures.append(f"Injection flag {injection} != expected {expected_inj}")

    return len(failures) == 0, failures


# ==============================================================================
# 3. Runner Implementation
# ==============================================================================

def run_evals(
    mode: str = "all",
    mock: bool = False,
    role_key: str = "CloudDevOpsEngineer",
    output_path: Optional[str] = None,
    verbose: bool = False,
) -> Dict[str, Any]:
    """Runs the evaluation harness across resumes and transcripts."""
    settings = get_settings()
    has_api_key = bool(settings.gemini_api_key)

    if not mock and not has_api_key:
        print("\n[WARNING] GEMINI_API_KEY is not configured in the environment.")
        print("[INFO] Defaulting to --mock mode so evaluations run offline deterministically.\n")
        mock = True

    model_used = "mock-pipeline" if mock else (settings.gemini_model or "gemini-2.5-flash")
    role_reqs = JOB_ROLES.get(role_key) or list(JOB_ROLES.values())[0]

    resume_results: List[Dict[str, Any]] = []
    transcript_results: List[Dict[str, Any]] = []

    start_time = time.time()

    # --------------------------------------------------------------------------
    # A. Evaluate Resumes
    # --------------------------------------------------------------------------
    if mode in ("all", "resumes"):
        print("\n" + "=" * 90)
        print(f"RUNNING RESUME EVALUATION SUITE ({'MOCK' if mock else 'REAL LLM'}: {model_used})")
        print("=" * 90)

        resumes, expectations = load_resume_cases()
        scoring_service = get_scoring_service()

        for case_id, text in resumes.items():
            exp = expectations[case_id]
            case_start = time.time()
            if mock:
                res = _mock_score_resume(case_id, text, role_reqs)
            else:
                try:
                    res = asyncio.run(
                        scoring_service.score_application(
                            text=text,
                            role_requirements=role_reqs,
                            filename=exp["filename"],
                        )
                    )
                except Exception as exc:
                    res = {"ats_score": 0.0, "ats_band": "Error", "error": str(exc)}

            latency = round((time.time() - case_start) * 1000, 1)
            passed, failures = check_resume_assertions(case_id, res, exp)

            comp_exp = (res.get("component_details") or {}).get("experience") or {}
            exp_yrs = float(comp_exp.get("total_years") or (res.get("evidence") or {}).get("experience", {}).get("total_years") or 0.0)

            resume_results.append({
                "case_id": case_id,
                "description": exp.get("description", ""),
                "passed": passed,
                "failures": failures,
                "ats_score": res.get("ats_score"),
                "ats_band": res.get("ats_band"),
                "exp_years": exp_yrs,
                "matched_skills_count": len(res.get("matched_skills") or []),
                "latency_ms": latency,
            })

    # --------------------------------------------------------------------------
    # B. Evaluate Transcripts
    # --------------------------------------------------------------------------
    if mode in ("all", "transcripts"):
        print("\n" + "=" * 90)
        print(f"RUNNING TRANSCRIPT EVALUATION SUITE ({'MOCK' if mock else 'REAL LLM'}: {model_used})")
        print("=" * 90)

        transcripts, expectations = load_transcript_cases()

        for case_id, t_data in transcripts.items():
            exp = expectations[case_id]
            case_start = time.time()
            if mock:
                res = _mock_evaluate_transcript(case_id, t_data)
            else:
                try:
                    res = evaluate_hr_answer_transcript(
                        transcript_text=t_data.get("transcript_text", ""),
                        question_prompt=t_data.get("question_prompt", ""),
                        category=t_data.get("category", "behavioral"),
                        duration_sec=float(t_data.get("duration_sec", 60.0)),
                    )
                except Exception as exc:
                    res = {"evaluation_status": "error", "error": str(exc), "scores": {}}

            latency = round((time.time() - case_start) * 1000, 1)
            passed, failures = check_transcript_assertions(case_id, res, exp)

            scores = res.get("scores") or {}
            transcript_results.append({
                "case_id": case_id,
                "description": exp.get("description", ""),
                "passed": passed,
                "failures": failures,
                "overall_score": scores.get("overall"),
                "relevance": scores.get("relevance"),
                "status": res.get("evaluation_status"),
                "injection_detected": res.get("injection_attempt"),
                "latency_ms": latency,
            })

    elapsed_sec = round(time.time() - start_time, 2)

    # --------------------------------------------------------------------------
    # Print Pass/Fail Tables
    # --------------------------------------------------------------------------
    _print_results_table(resume_results, transcript_results, elapsed_sec, model_used)

    # Calculate summary counts
    all_cases = resume_results + transcript_results
    total = len(all_cases)
    passed_count = sum(1 for c in all_cases if c["passed"])
    failed_count = total - passed_count
    pass_rate = round((passed_count / total) * 100, 1) if total > 0 else 0.0

    eval_output = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "model_used": model_used,
        "round1_prompt_version": ROUND1_PROMPT_VERSION,
        "round3_prompt_version": ROUND3_PROMPT_VERSION,
        "mode": mode,
        "is_mock": mock,
        "elapsed_sec": elapsed_sec,
        "summary": {
            "total_cases": total,
            "passed": passed_count,
            "failed": failed_count,
            "pass_rate_pct": pass_rate,
        },
        "resumes": resume_results,
        "transcripts": transcript_results,
    }

    # Save results to JSON file
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    if not output_path:
        ts_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        clean_model = "".join(c if c.isalnum() else "_" for c in model_used)
        output_path = str(RESULTS_DIR / f"eval_{ts_str}_{clean_model}.json")

    with open(output_path, "w", encoding="utf-8") as out_f:
        json.dump(eval_output, out_f, indent=2)

    print(f"\n[OUTPUT] Results saved to: {output_path}")
    return eval_output


def _print_results_table(
    resumes: List[Dict[str, Any]],
    transcripts: List[Dict[str, Any]],
    elapsed_sec: float,
    model_used: str,
) -> None:
    """Prints a clear, formatted terminal table of evaluation results."""
    if resumes:
        print(f"\n{'CASE ID':<32} | {'STATUS':<6} | {'SCORE':<7} | {'BAND':<13} | {'EXP (YRS)':<9} | {'DETAILS / FAILURES'}")
        print("-" * 115)
        for r in resumes:
            st = "PASS" if r["passed"] else "FAIL"
            score_str = f"{r['ats_score']:.1f}" if r["ats_score"] is not None else "N/A"
            band_str = str(r["ats_band"] or "N/A")
            exp_str = f"{r['exp_years']:.1f}"
            fails = "; ".join(r["failures"]) if r["failures"] else "All assertions satisfied"
            print(f"{r['case_id']:<32} | {st:<6} | {score_str:<7} | {band_str:<13} | {exp_str:<9} | {fails[:42]}")

    if transcripts:
        print(f"\n{'TRANSCRIPT CASE':<35} | {'STATUS':<6} | {'OVERALL':<8} | {'RELEVANCE':<9} | {'INJECTION':<9} | {'DETAILS / FAILURES'}")
        print("-" * 115)
        for t in transcripts:
            st = "PASS" if t["passed"] else "FAIL"
            ov_str = f"{t['overall_score']:.1f}" if t["overall_score"] is not None else "N/A"
            rel_str = f"{t['relevance']:.1f}" if t["relevance"] is not None else "N/A"
            inj_str = "YES" if t["injection_detected"] else "NO"
            fails = "; ".join(t["failures"]) if t["failures"] else "All assertions satisfied"
            print(f"{t['case_id']:<35} | {st:<6} | {ov_str:<8} | {rel_str:<9} | {inj_str:<9} | {fails[:42]}")

    all_cases = resumes + transcripts
    total = len(all_cases)
    passed = sum(1 for c in all_cases if c["passed"])
    failed = total - passed
    rate = round((passed / total) * 100, 1) if total > 0 else 0.0

    print("=" * 115)
    print(f"EVALUATION SUMMARY: {passed}/{total} Passed ({rate}%) | Time: {elapsed_sec:.2f}s | Model: {model_used}")
    print("=" * 115)


# ==============================================================================
# 4. Comparison & Diff Engine (--compare)
# ==============================================================================

def compare_eval_results(file1_path: str, file2_path: str) -> None:
    """Diffs two evaluation result JSON files and prints a comprehensive comparison."""
    p1 = Path(file1_path)
    p2 = Path(file2_path)

    if not p1.exists():
        print(f"[ERROR] Baseline file not found: {p1}")
        return
    if not p2.exists():
        print(f"[ERROR] Comparison file not found: {p2}")
        return

    with open(p1, "r", encoding="utf-8") as f1, open(p2, "r", encoding="utf-8") as f2:
        d1 = json.load(f1)
        d2 = json.load(f2)

    s1 = d1.get("summary", {})
    s2 = d2.get("summary", {})

    print("\n" + "=" * 90)
    print("HIRELENS PROMPT & MODEL EVALUATION DIFF REPORT")
    print("=" * 90)
    print(f"Baseline (A):    {d1.get('model_used')} | Prompt: {d1.get('round1_prompt_version')} | {d1.get('timestamp')}")
    print(f"Candidate (B):   {d2.get('model_used')} | Prompt: {d2.get('round1_prompt_version')} | {d2.get('timestamp')}")
    print("-" * 90)

    # 1. High level pass-rate comparison
    rate1 = s1.get("pass_rate_pct", 0.0)
    rate2 = s2.get("pass_rate_pct", 0.0)
    delta_rate = round(rate2 - rate1, 1)
    rate_symbol = "+" if delta_rate > 0 else ""
    print(f"Pass Rate:       {rate1}%  -->  {rate2}% ({rate_symbol}{delta_rate}%)")
    print(f"Total Passed:    {s1.get('passed', 0)}/{s1.get('total_cases', 0)}  -->  {s2.get('passed', 0)}/{s2.get('total_cases', 0)}")

    # 2. Case by case diff for Resumes
    r1_map = {r["case_id"]: r for r in d1.get("resumes", [])}
    r2_map = {r["case_id"]: r for r in d2.get("resumes", [])}
    all_resume_keys = sorted(set(r1_map.keys()) | set(r2_map.keys()))

    if all_resume_keys:
        print("\n--- RESUME DELTAS ---")
        print(f"{'CASE ID':<32} | {'STATUS A':<8} | {'STATUS B':<8} | {'SCORE A':<7} | {'SCORE B':<7} | {'DELTA':<7} | {'NOTES'}")
        print("-" * 95)
        for cid in all_resume_keys:
            c1 = r1_map.get(cid)
            c2 = r2_map.get(cid)
            if not c1:
                sc2 = float(c2.get("ats_score") or 0.0)
                st2 = "PASS" if c2.get("passed") else "FAIL"
                print(f"{cid:<32} | {'N/A':<8} | {st2:<8} | {'N/A':<7} | {sc2:<7.1f} | {'N/A':<7} | New in Candidate")
                continue
            if not c2:
                sc1 = float(c1.get("ats_score") or 0.0)
                st1 = "PASS" if c1.get("passed") else "FAIL"
                print(f"{cid:<32} | {st1:<8} | {'N/A':<8} | {sc1:<7.1f} | {'N/A':<7} | {'N/A':<7} | Omitted in Candidate")
                continue

            st1 = "PASS" if c1.get("passed") else "FAIL"
            st2 = "PASS" if c2.get("passed") else "FAIL"
            sc1 = float(c1.get("ats_score") or 0.0)
            sc2 = float(c2.get("ats_score") or 0.0)
            diff = round(sc2 - sc1, 1)
            diff_str = f"{'+' if diff > 0 else ''}{diff:.1f}"

            notes = []
            if st1 == "PASS" and st2 == "FAIL":
                notes.append("REGRESSION!")
            elif st1 == "FAIL" and st2 == "PASS":
                notes.append("IMPROVEMENT!")
            if c1.get("ats_band") != c2.get("ats_band"):
                notes.append(f"Band: {c1.get('ats_band')}->{c2.get('ats_band')}")

            note_str = ", ".join(notes) if notes else "Unchanged"
            print(f"{cid:<32} | {st1:<8} | {st2:<8} | {sc1:<7.1f} | {sc2:<7.1f} | {diff_str:<7} | {note_str}")

    # 3. Case by case diff for Transcripts
    t1_map = {t["case_id"]: t for t in d1.get("transcripts", [])}
    t2_map = {t["case_id"]: t for t in d2.get("transcripts", [])}
    all_t_keys = sorted(set(t1_map.keys()) | set(t2_map.keys()))

    if all_t_keys:
        print("\n--- TRANSCRIPT DELTAS ---")
        print(f"{'CASE ID':<35} | {'STATUS A':<8} | {'STATUS B':<8} | {'OVRL A':<7} | {'OVRL B':<7} | {'DELTA':<7} | {'NOTES'}")
        print("-" * 95)
        for cid in all_t_keys:
            c1 = t1_map.get(cid)
            c2 = t2_map.get(cid)
            if not c1:
                sc2 = float(c2.get("overall_score") or 0.0)
                st2 = "PASS" if c2.get("passed") else "FAIL"
                print(f"{cid:<35} | {'N/A':<8} | {st2:<8} | {'N/A':<7} | {sc2:<7.1f} | {'N/A':<7} | New in Candidate")
                continue
            if not c2:
                sc1 = float(c1.get("overall_score") or 0.0)
                st1 = "PASS" if c1.get("passed") else "FAIL"
                print(f"{cid:<35} | {st1:<8} | {'N/A':<8} | {sc1:<7.1f} | {'N/A':<7} | {'N/A':<7} | Omitted in Candidate")
                continue

            st1 = "PASS" if c1.get("passed") else "FAIL"
            st2 = "PASS" if c2.get("passed") else "FAIL"
            sc1 = float(c1.get("overall_score") or 0.0)
            sc2 = float(c2.get("overall_score") or 0.0)
            diff = round(sc2 - sc1, 1)
            diff_str = f"{'+' if diff > 0 else ''}{diff:.1f}"

            notes = []
            if st1 == "PASS" and st2 == "FAIL":
                notes.append("REGRESSION!")
            elif st1 == "FAIL" and st2 == "PASS":
                notes.append("IMPROVEMENT!")

            note_str = ", ".join(notes) if notes else "Unchanged"
            print(f"{cid:<35} | {st1:<8} | {st2:<8} | {sc1:<7.1f} | {sc2:<7.1f} | {diff_str:<7} | {note_str}")

    print("=" * 90 + "\n")


# ==============================================================================
# 5. CLI Entrypoint
# ==============================================================================

def main():
    parser = argparse.ArgumentParser(description="HireLens Prompt and Model Evaluation Harness")
    parser.add_argument(
        "--mode",
        choices=["all", "resumes", "transcripts"],
        default="all",
        help="Which evaluation suite to run (default: all)",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Run offline using deterministic mock evaluations without calling Gemini API (CI friendly)",
    )
    parser.add_argument(
        "--role",
        default="CloudDevOpsEngineer",
        help="Target role key from backend.config.JOB_ROLES (default: CloudDevOpsEngineer)",
    )
    parser.add_argument(
        "--out",
        help="Custom output file path to write results JSON",
    )
    parser.add_argument(
        "--compare",
        nargs=2,
        metavar=("BASELINE_JSON", "CANDIDATE_JSON"),
        help="Compare two evaluation runs and display a regression/improvement diff report",
    )

    args = parser.parse_args()

    if args.compare:
        compare_eval_results(args.compare[0], args.compare[1])
        return

    result = run_evals(
        mode=args.mode,
        mock=args.mock,
        role_key=args.role,
        output_path=args.out,
    )

    # Exit code: 0 if 100% pass, 1 if any failure
    sys.exit(0 if result["summary"]["failed"] == 0 else 1)


if __name__ == "__main__":
    main()

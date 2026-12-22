import asyncio
import time
from typing import Any

from backend.config import ATS_SHORTLIST_MIN
from backend.core.config import get_settings
from backend.core.logging import get_logger
from backend.scoring_config import SCORING_CONFIG_VERSION
from backend.utils.ai_analyzer import GeminiAnalyzer
from backend.utils.analyzer import DepthAnalyzer, normalize_role_requirements

logger = get_logger(__name__)

RULE_VERSION = "round1-rules-v4"
PROMPT_VERSION = "round1-ai-v4"


def _as_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if item]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _num(value: Any) -> float | None:
    try:
        if value is None:
            return None
        number = float(value)
        return max(0.0, min(100.0, round(number, 2)))
    except (TypeError, ValueError):
        return None


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        key = item.strip().lower()
        if key and key not in seen:
            seen.add(key)
            result.append(item.strip())
    return result


def _build_accurate_strengths_and_gaps(
    rule_result: dict,
    role_requirements: dict,
    ai_result: dict | None = None,
) -> tuple[list[str], list[str]]:
    comp = rule_result.get("component_details") or {}
    skills_comp = comp.get("skills") or {}
    exp_comp = comp.get("experience") or {}
    edu_comp = comp.get("education") or {}
    proj_comp = comp.get("projects") or {}
    ats_comp = comp.get("ats") or {}

    matched = _as_list(rule_result.get("matched_skills"))
    missing = _as_list(rule_result.get("missing_skills"))
    preferred_matched = _as_list(rule_result.get("preferred_matched"))

    strengths: list[str] = []
    gaps: list[str] = []

    # 1. Experience Evaluation
    total_years = float(exp_comp.get("total_years") or 0.0)
    req_years = float(exp_comp.get("required_years") or 0.0)
    role_rel = float(exp_comp.get("role_relevance") or 0.0)

    if req_years > 0:
        if total_years >= req_years:
            strengths.append(
                f"Strong professional experience: {total_years:g} years detected, meeting the {req_years:g}-year requirement for this role."
            )
        elif total_years == 0:
            gaps.append(
                f"Lacks professional experience: 0 years detected against a {req_years:g}-year requirement for this role."
            )
        else:
            gaps.append(
                f"Insufficient experience: {total_years:g} year(s) detected against a {req_years:g}-year requirement."
            )
    else:
        if total_years > 0:
            strengths.append(
                f"Valuable practical experience: possesses {total_years:g} year(s) of industry work experience for an entry-level position."
            )

    if role_rel >= 70 and total_years > 0:
        strengths.append("Work history shows high direct relevance and alignment with the target role.")
    elif role_rel < 35 and total_years > 0:
        gaps.append("Prior work experience has limited direct relevance to the target job responsibilities.")

    # 2. Project Portfolio Evaluation
    proj_count = int(proj_comp.get("project_count") or 0)
    best_proj = proj_comp.get("best_project") or {}
    best_score = float(best_proj.get("score") or 0.0)
    best_techs = _as_list(best_proj.get("technologies"))

    if proj_count >= 1 and (best_score >= 55 or len(best_techs) >= 3):
        tech_str = f" using {', '.join(best_techs[:4])}" if best_techs else ""
        strengths.append(
            f"Sound project portfolio: demonstrated {proj_count} technical project(s){tech_str} with hands-on implementation."
        )
        if best_proj.get("metrics") or best_proj.get("impact_terms"):
            strengths.append("Project work highlights quantifiable results, measurable performance, or engineering impact.")
        if best_proj.get("complexity_terms"):
            strengths.append("Projects exhibit architectural depth (e.g. APIs, database integration, authentication, or CI/CD).")
    elif proj_count >= 1:
        strengths.append(f"Hands-on project experience: demonstrates {proj_count} practical project(s) applying technical skills.")
        if best_score < 40:
            gaps.append("Projects lack technical depth, architectural detail, or quantifiable engineering outcomes.")
    else:
        gaps.append("Lacks technical project portfolio: no documented technical projects found demonstrating practical application of key skills.")

    # 3. Core Skills Evaluation
    coverage = float(skills_comp.get("required_coverage") or 0.0)
    if matched:
        if coverage >= 70:
            strengths.append(
                f"High technical skill match: verified proficiency in {len(matched)} key required skills ({', '.join(matched[:5])})."
            )
        else:
            strengths.append(f"Demonstrated proficiency in key skills: {', '.join(matched[:4])}.")

    if preferred_matched:
        strengths.append(f"Possesses preferred bonus competencies: {', '.join(preferred_matched[:3])}.")

    if missing:
        gaps.append(f"Missing core required skills: {', '.join(missing[:4])}.")
        if len(missing) > 4:
            gaps.append(f"Additional missing technical requirements: {', '.join(missing[4:8])}.")

    # 4. Education & Certifications
    degree = edu_comp.get("degree")
    fields = _as_list(edu_comp.get("fields"))
    field_str = fields[0] if fields else ""
    certs = _as_list(edu_comp.get("relevant_certifications"))

    if degree and float(edu_comp.get("degree_match") or 0) >= 70:
        field_part = f" in {field_str}" if field_str else ""
        strengths.append(f"Relevant academic qualification: holds {degree}{field_part}.")
    elif not degree and float(edu_comp.get("degree_match") or 0) < 50:
        gaps.append("No formal degree or technical academic qualifications detected.")

    if certs:
        strengths.append(f"Holds relevant industry certification(s): {', '.join(certs[:2])}.")

    # 5. ATS & Presentation Quality
    missing_sections = _as_list(ats_comp.get("missing_sections"))
    if missing_sections:
        gaps.append(f"Resume is missing key standard sections: {', '.join(missing_sections)}.")
    elif float((rule_result.get("parameter_scores") or {}).get("ats") or 0) >= 80:
        strengths.append("Resume is well-structured, clear, and optimized for ATS keyword and section scanning.")

    # Incorporate AI observations if available and specific
    if ai_result:
        ai_strengths = _as_list(ai_result.get("strengths"))
        ai_weaknesses = _as_list(ai_result.get("weaknesses"))
        for s in ai_strengths:
            if isinstance(s, str) and len(s) > 10 and not any(s.lower() in existing.lower() for existing in strengths):
                strengths.append(s)
        for w in ai_weaknesses:
            if isinstance(w, str) and len(w) > 10 and not any(w.lower() in existing.lower() for existing in gaps):
                gaps.append(w)

    return _dedupe(strengths), _dedupe(gaps)


class ScoringService:
    def __init__(self) -> None:
        settings = get_settings()
        self.gemini = (
            GeminiAnalyzer(settings.gemini_api_key, settings.gemini_model)
            if settings.gemini_api_key
            else None
        )
        self.rules = DepthAnalyzer(ai_api_key=None)

    async def score(
        self,
        text: str,
        role: dict | str,
        filename: str,
        required_skills: list[str] | None = None,
        role_display: str | None = None,
        candidate_name: str | None = None,
        college_name: str | None = None,
        today: Any | None = None,
    ) -> dict:
        role_requirements = normalize_role_requirements(role)
        if required_skills and not role_requirements.get("skills_required"):
            role_requirements["skills_required"] = _as_list(required_skills)

        rule_started = time.perf_counter()
        rule_result = await self.rules.analyze(
            text, role_requirements, filename, ai_evidence=None
        )
        rules_ms = round((time.perf_counter() - rule_started) * 1000, 2)
        ai_result = None
        ai_ms = None

        if self.gemini:
            ai_started = time.perf_counter()
            try:
                ai_result = await asyncio.wait_for(
                    self.gemini.analyze_resume_semantically(
                        text,
                        role_display or role_requirements["title"],
                        filename,
                        role_requirements.get("skills_required") or [],
                        role_requirements.get("preferred_skills") or [],
                        role_requirements.get("description") or "",
                        candidate_name=candidate_name,
                        college_name=college_name,
                        today=today,
                        min_experience=role_requirements.get("min_experience"),
                        education_required=role_requirements.get("education_required"),
                    ),
                    timeout=50.0,
                )
            except asyncio.TimeoutError:
                logger.warning("Gemini timed out for %s", filename)
            except Exception as exc:
                logger.warning("Gemini failed for %s: %s", filename, exc)
            finally:
                ai_ms = round((time.perf_counter() - ai_started) * 1000, 2)

        if isinstance(ai_result, dict):
            rule_started = time.perf_counter()
            rule_result = await self.rules.analyze(
                text, role_requirements, filename, ai_evidence=ai_result
            )
            rules_ms = round((time.perf_counter() - rule_started) * 1000, 2)
        else:
            ai_result = None

        ats_score = _num(rule_result.get("final_score")) or 0.0
        ai_model = (
            str(ai_result.get("_model") or get_settings().gemini_model)
            if ai_result
            else None
        )
        band = str(rule_result.get("band") or "Unscored")
        breakdown = rule_result.get("parameter_scores", {})
        feedback = rule_result.get("feedback", {})
        fallback_report = rule_result.get("final_report") or {}
        matched = _as_list(rule_result.get("matched_skills"))
        missing = _as_list(rule_result.get("missing_skills"))
        preferred_matched = _as_list(rule_result.get("preferred_matched"))

        ai_report = ai_result.get("final_report") if ai_result else None
        if isinstance(ai_report, dict) and ai_report:
            non_empty_ai_report = {k: v for k, v in ai_report.items() if v}
            final_report = {**fallback_report, **non_empty_ai_report}
            final_report["executive_summary"] = fallback_report.get(
                "executive_summary", ai_report.get("executive_summary", "")
            )
        else:
            final_report = fallback_report
        final_report["ats_band"] = band
        final_report["scoring_config_version"] = SCORING_CONFIG_VERSION
        final_report["weights"] = (rule_result.get("evidence") or {}).get("weights") or {}

        strengths, weaknesses = _build_accurate_strengths_and_gaps(
            rule_result, role_requirements, ai_result
        )
        improvements = _dedupe(
            _as_list(ai_result.get("improvements")) if ai_result else _as_list(
                fallback_report.get("action_plan")
            )
        )

        ats_checklist = _as_list(fallback_report.get("ats_optimization_checklist"))
        action_plan = _as_list(fallback_report.get("action_plan"))
        if isinstance(final_report, dict):
            ats_checklist = _as_list(
                final_report.get("ats_optimization_checklist")
            ) or ats_checklist
            action_plan = _as_list(final_report.get("action_plan")) or action_plan

        summary = ""
        if isinstance(final_report, dict):
            summary = str(final_report.get("executive_summary") or "")
        if not summary:
            summary = str(
                (ai_result or {}).get("recommendation_reasoning")
                or rule_result.get("recommendation_reasoning")
                or f"ATS assessment completed with a score of {ats_score}%."
            )

        reasoning = str(
            (ai_result or {}).get("recommendation_reasoning")
            or rule_result.get("recommendation_reasoning")
            or "Analysis complete."
        )
        ai_confidence = None
        if ai_result:
            try:
                ai_confidence = max(
                    0.0, min(1.0, float(ai_result.get("confidence") or 0))
                )
            except (TypeError, ValueError):
                ai_confidence = None

        round_status = "Passed" if ats_score >= ATS_SHORTLIST_MIN else "Under Review"
        evidence = rule_result.get("evidence") or {}
        ats_detail = (rule_result.get("component_details") or {}).get("ats") or {}

        candidate_feedback = {
            "summary": summary,
            "top_strengths": strengths,
            "biggest_gaps": weaknesses,
            "missing_skills": missing,
            "preferred_matched": preferred_matched,
            "improvements": improvements,
            "ats_checklist": ats_checklist,
            "next_steps": action_plan,
            "ats_band": band,
            "ai_confidence": ai_confidence,
            "ai_fallback": not bool(ai_result),
            "likely_english": ats_detail.get("likely_english", True),
            "language_warning": ats_detail.get("language_warning", ""),
            "evidence": evidence,
            "source": "rules+ai_evidence" if ai_result else "rules",
            "scoring_config_version": SCORING_CONFIG_VERSION,
        }

        logger.info(
            "Scoring %s: ats=%.2f band=%s ai_evidence=%s ai_model=%s "
            "rules_ms=%.1f ai_ms=%s",
            filename,
            ats_score,
            band,
            ai_result is not None,
            ai_model,
            rules_ms,
            ai_ms if ai_ms is not None else "-",
        )

        return {
            "ats_score": ats_score,
            "ai_score": None,
            "ats_band": band,
            "parameter_scores": {
                "skills": _num(breakdown.get("skills")),
                "experience": _num(breakdown.get("experience")),
                "education": _num(breakdown.get("education")),
                "projects": _num(breakdown.get("projects")),
                "presentation": _num(breakdown.get("ats")),
            },
            "matched_skills": matched,
            "missing_skills": missing,
            "preferred_matched": preferred_matched,
            "strengths": strengths,
            "weaknesses": weaknesses,
            "improvements": improvements,
            "recommendation": band,
            "recommendation_reasoning": reasoning,
            "final_report": final_report if isinstance(final_report, dict) else {},
            "candidate_feedback": candidate_feedback,
            "round_1_status": round_status,
            "rule_feedback": feedback,
            "evidence": evidence,
            "component_details": rule_result.get("component_details") or {},
            "ai_succeeded": ai_result is not None,
            "ai_confidence": ai_confidence,
            "ai_model": ai_model,
            "model_used": ai_model,
            "timings": {"rules_ms": rules_ms, "ai_ms": ai_ms},
            "prompt_version": str((ai_result or {}).get("prompt_version") or PROMPT_VERSION),
            "rule_version": RULE_VERSION,
            "scoring_config_version": SCORING_CONFIG_VERSION,
            "raw_ai": ai_result,
        }


_scoring_service: ScoringService | None = None


def get_scoring_service() -> ScoringService:
    global _scoring_service
    if _scoring_service is None:
        _scoring_service = ScoringService()
    return _scoring_service

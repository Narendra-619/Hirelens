import asyncio

from backend.config import JOB_ROLES
from backend.scoring_config import classify_ats_band, compute_round2_weighted_score
from backend.utils.analyzer import DepthAnalyzer, normalize_role_requirements

GOOD_RESUME = """Jane Doe
Full Stack Developer
Summary
Full stack developer with 2 years building web applications.
Skills
HTML, CSS, JavaScript, React, Node.js, Express.js, MongoDB, SQL, REST APIs, Git, Authentication, Deployment
Experience
Full Stack Developer | 2022 - 2024
Built a customer portal with React and Node.js, reduced page load time by 40%.
Deployed services on AWS and automated CI/CD releases.
Projects
Built an e-commerce platform with React, Node.js, MongoDB, JWT authentication and payment integration.
Deployed on AWS and supported 10,000 users.
Education
B.Tech in Computer Science
Certifications
AWS Certified Developer
"""

THIN_RESUME = """Alex Doe
Aspiring Software Trainee
Skills
Communication, Teamwork
Education
B.Tech in Computer Science
"""


def analyze(text, role, filename, ai_evidence=None):
    coro = DepthAnalyzer().analyze(text, role, filename, ai_evidence=ai_evidence)
    try:
        coro.send(None)
    except StopIteration as exc:
        return exc.value


def test_strong_resume_scores_high_without_ai():
    result = analyze(GOOD_RESUME, JOB_ROLES["FullStackDeveloper"], "jane.pdf")
    assert result["final_score"] >= 80
    assert result["band"] == "Strong Match"
    assert result["matched_skills"] == JOB_ROLES["FullStackDeveloper"]["skills_required"]
    assert result["parameter_scores"]["projects"] >= 70
    assert result["parameter_scores"]["ats"] >= 70
    assert result["ai_assisted"] is False


def test_low_match_never_auto_rejects():
    result = analyze(THIN_RESUME, JOB_ROLES["FullStackDeveloper"], "alex.docx")
    assert result["band"] == "Low Match"
    assert result["decision"] == "Low Match"
    assert "decision_status" not in result
    assert "React" in result["missing_skills"]


def test_entry_level_role_does_not_penalize_zero_years():
    result = analyze(THIN_RESUME, JOB_ROLES["FullStackDeveloper"], "alex.docx")
    experience = result["component_details"]["experience"]
    assert experience["required_years"] == 0
    assert experience["total_years"] == 0
    assert experience["years_match"] == 100
    assert result["parameter_scores"]["experience"] >= 60


def test_dynamic_min_experience_changes_experience_score():
    entry_role = dict(JOB_ROLES["FullStackDeveloper"])
    entry_role["min_experience"] = 0
    required_role = dict(JOB_ROLES["FullStackDeveloper"])
    required_role["min_experience"] = 3

    entry = analyze(THIN_RESUME, entry_role, "alex.docx")
    required = analyze(THIN_RESUME, required_role, "alex.docx")

    assert entry["parameter_scores"]["experience"] > required["parameter_scores"]["experience"]
    assert required["component_details"]["experience"]["years_match"] == 0


def test_ai_evidence_can_fill_a_missing_skill():
    resume = THIN_RESUME + "\nProjects\nBuilt a small web app.\n"
    ai_evidence = {
        "skills": [
            {
                "name": "React",
                "evidence": "demonstrated",
                "contexts": ["projects"],
                "evidence_text": "Built a small web app with React.",
                "confidence": 0.9,
            }
        ],
        "confidence": 0.8,
    }

    without_ai = analyze(resume, JOB_ROLES["FullStackDeveloper"], "alex.docx")
    with_ai = analyze(
        resume,
        JOB_ROLES["FullStackDeveloper"],
        "alex.docx",
        ai_evidence=ai_evidence,
    )

    assert with_ai["ai_assisted"] is True
    assert "React" in with_ai["matched_skills"]
    assert with_ai["parameter_scores"]["skills"] > without_ai["parameter_scores"]["skills"]


def test_ats_keyword_coverage_is_evidence_based():
    good = analyze(GOOD_RESUME, JOB_ROLES["FullStackDeveloper"], "jane.pdf")
    thin = analyze(THIN_RESUME, JOB_ROLES["FullStackDeveloper"], "alex.docx")

    good_coverage = good["component_details"]["ats"]["keyword_coverage"]
    thin_coverage = thin["component_details"]["ats"]["keyword_coverage"]
    assert 0 <= thin_coverage <= 1
    assert 0 <= good_coverage <= 1
    assert good_coverage > thin_coverage


def test_band_boundaries():
    assert classify_ats_band(80) == "Strong Match"
    assert classify_ats_band(79.99) == "Shortlist Recommended"
    assert classify_ats_band(70) == "Shortlist Recommended"
    assert classify_ats_band(69.99) == "Needs Review"
    assert classify_ats_band(50) == "Needs Review"
    assert classify_ats_band(49.99) == "Low Match"
    assert classify_ats_band(None) is None


def _mcq_breakdown(tiers: dict[str, tuple[int, int]], points: dict[str, float]) -> list[dict]:
    """Builds a Round 2 breakdown with (correct, total) per difficulty tier."""
    items = []
    for tier, (correct, total) in tiers.items():
        for i in range(total):
            items.append(
                {
                    "type": "mcq",
                    "difficulty": tier,
                    "points_possible": points[tier],
                    "points_earned": points[tier] if i < correct else 0,
                }
            )
    return items


ROUND2_POINTS = {"easy": 3.0, "medium": 5.0, "hard": 5.0}


def test_round2_hard_answers_outweigh_medium_answers():
    medium_only = compute_round2_weighted_score(
        _mcq_breakdown({"easy": (0, 10), "medium": (5, 5), "hard": (0, 3)}, ROUND2_POINTS)
    )
    hard_only = compute_round2_weighted_score(
        _mcq_breakdown({"easy": (0, 10), "medium": (0, 5), "hard": (3, 3)}, ROUND2_POINTS)
    )

    assert medium_only == 35.0
    assert hard_only == 45.0
    assert hard_only > medium_only


def test_round2_weighted_score_combines_sections():
    # Every MCQ correct is 70% of the score; coding adds the remaining 30%.
    mcq_all = _mcq_breakdown(
        {"easy": (10, 10), "medium": (5, 5), "hard": (3, 3)}, ROUND2_POINTS
    )
    assert compute_round2_weighted_score(mcq_all) == 100.0

    coding = [
        {"type": "coding", "points_possible": 12.0, "points_earned": 12.0},
        {"type": "coding", "points_possible": 18.0, "points_earned": 18.0},
    ]
    assert compute_round2_weighted_score(mcq_all + coding) == 100.0
    half_coding = [{"type": "coding", "points_possible": 12.0, "points_earned": 6.0}]
    assert compute_round2_weighted_score(mcq_all + half_coding) == 85.0
    assert compute_round2_weighted_score([]) == 0.0


def test_round2_weighted_score_renormalizes_missing_tiers():
    # Legacy packages that shipped without a hard tier are scored on the tiers
    # they contain instead of losing 45% of the MCQ section outright.
    no_hard = _mcq_breakdown(
        {"easy": (10, 10), "medium": (5, 5)}, ROUND2_POINTS
    )
    assert compute_round2_weighted_score(no_hard) == 100.0


def test_legacy_role_shape_is_normalized():
    normalized = normalize_role_requirements(
        {
            "slug": "FullStackDeveloper",
            "title": "Full Stack Developer",
            "skills_required": ["React"],
            "min_experience": 2,
            "education_required": {"degree": "B.Tech", "branch": ["CSE", "IT"]},
        }
    )
    assert normalized["education_required"]["levels"] == ["bachelor"]
    assert "computer science" in normalized["education_required"]["fields"]
    assert "information technology" in normalized["education_required"]["fields"]

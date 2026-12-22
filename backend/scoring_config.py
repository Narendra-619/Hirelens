"""Versioned scoring configuration for the deterministic ATS.

The AI model produces evidence, not the authoritative score. These weights and
bands are the only place where ATS scoring policy should live.
"""

from __future__ import annotations

import math

from backend.config import ATS_HOLD_MIN, ATS_SHORTLIST_MIN, ATS_STRONG_MATCH_MIN

SCORING_CONFIG_VERSION = "round1-rules-v4"

OVERALL_WEIGHTS = {
    "skills": 0.40,
    "experience": 0.25,
    "education": 0.10,
    "projects": 0.15,
    "ats": 0.10,
}

COMPONENT_WEIGHTS = {
    "skills": {
        "required_coverage": 0.50,
        "contextual_relevance": 0.30,
        "evidence_proficiency": 0.20,
    },
    "experience": {
        "years": 0.40,
        "role_relevance": 0.30,
        "skills_used": 0.20,
        "stability": 0.10,
    },
    "education": {
        "degree": 0.40,
        "field": 0.30,
        "certifications": 0.20,
        "additional_qualifications": 0.10,
    },
    "projects": {
        "domain": 0.35,
        "technical_depth": 0.25,
        "complexity": 0.20,
        "impact": 0.20,
    },
    "ats": {
        "readability": 0.30,
        "sections": 0.25,
        "keyword_coverage": 0.30,
        "structure": 0.15,
    },
}

# Preferred skills can improve the skills score, but cannot dominate it.
PREFERRED_SKILL_BONUS_MAX = 5.0

BANDS = [
    {
        "status": "Strong Match",
        "label": f"{ATS_STRONG_MATCH_MIN} and above",
        "min": ATS_STRONG_MATCH_MIN,
        "max": 100,
    },
    {
        "status": "Shortlist Recommended",
        "label": f"{ATS_SHORTLIST_MIN} to below {ATS_STRONG_MATCH_MIN}",
        "min": ATS_SHORTLIST_MIN,
        "max": ATS_STRONG_MATCH_MIN,
        "max_exclusive": True,
    },
    {
        "status": "Needs Review",
        "label": f"{ATS_HOLD_MIN} to below {ATS_SHORTLIST_MIN}",
        "min": ATS_HOLD_MIN,
        "max": ATS_SHORTLIST_MIN,
        "max_exclusive": True,
    },
    {
        "status": "Low Match",
        "label": f"Below {ATS_HOLD_MIN}",
        "min": 0,
        "max": ATS_HOLD_MIN,
        "max_exclusive": True,
    },
]


def classify_ats_band(score: float | None) -> str | None:
    if score is None:
        return None
    value = max(0.0, min(100.0, float(score)))
    for band in BANDS:
        if value >= band["min"] and (
            value < band["max"] if band.get("max_exclusive") else value <= band["max"]
        ):
            return band["status"]
    return None


def screening_config() -> dict:
    return {
        "strong_match_min": ATS_STRONG_MATCH_MIN,
        "shortlist_min": ATS_SHORTLIST_MIN,
        "hold_min": ATS_HOLD_MIN,
        "version": SCORING_CONFIG_VERSION,
        "weights": OVERALL_WEIGHTS,
        "bands": BANDS,
    }


def get_scoring_profile(role_slug: str | None = None) -> dict:
    """Return the scoring profile for a role.

    Role-specific overrides can be added here later without changing the
    analyzer. The default profile is intentionally shared today so that the
    score remains explainable and comparable across roles.
    """

    return {
        "version": SCORING_CONFIG_VERSION,
        "overall_weights": OVERALL_WEIGHTS,
        "component_weights": COMPONENT_WEIGHTS,
        "preferred_skill_bonus_max": PREFERRED_SKILL_BONUS_MAX,
    }


# --------------------------------------------------------------------------
# Round 2 Technical Assessment Weighting
# --------------------------------------------------------------------------
# Question points (3/5/5 per MCQ and 12/18 per coding problem) are display
# values that sum to 100. The authoritative Round 2 score is tier-normalized
# instead: each difficulty tier is measured as a percentage of the questions
# the candidate actually received, so an identical number of medium and hard
# correct answers no longer produces an identical score.
ROUND2_MCQ_TIER_WEIGHTS = {
    "easy": 0.20,
    "medium": 0.35,
    "hard": 0.45,
}

ROUND2_SECTION_WEIGHTS = {
    "mcq": 0.70,
    "coding": 0.30,
}


def _round2_tier_ratio(items: list[dict]) -> float | None:
    possible = sum(float(item.get("points_possible") or 0) for item in items)
    if possible <= 0:
        return None
    earned = sum(float(item.get("points_earned") or 0) for item in items)
    return max(0.0, min(1.0, earned / possible))


def compute_round2_weighted_score(breakdown: list[dict] | None) -> float:
    """Computes the Round 2 score from a tier-normalized breakdown.

    MCQ tiers score 20% / 35% / 45% of the MCQ section, which itself is 70% of
    the total; coding is the remaining 30%. Weights are renormalized over the
    tiers/sections actually present so a legacy package that shipped without a
    hard tier is scored on the sections it did contain, rather than being
    penalized for questions it never asked.
    """
    items = [item for item in (breakdown or []) if isinstance(item, dict)]
    mcq_items = [item for item in items if item.get("type") == "mcq"]
    coding_items = [item for item in items if item.get("type") == "coding"]

    mcq_ratio = 0.0
    tier_weight_total = 0.0
    if mcq_items:
        # An unlabelled or unrecognised difficulty is scored as medium rather
        # than silently dropped from the MCQ section.
        bucketed: dict[str, list[dict]] = {tier: [] for tier in ROUND2_MCQ_TIER_WEIGHTS}
        for item in mcq_items:
            tier = str(item.get("difficulty") or "").strip().lower()
            bucketed[tier if tier in bucketed else "medium"].append(item)
        for tier, weight in ROUND2_MCQ_TIER_WEIGHTS.items():
            ratio = _round2_tier_ratio(bucketed[tier])
            if ratio is None:
                continue
            mcq_ratio += ratio * weight
            tier_weight_total += weight
        mcq_ratio = mcq_ratio / tier_weight_total if tier_weight_total else 0.0

    coding_ratio = _round2_tier_ratio(coding_items) or 0.0

    section_weight_total = 0.0
    weighted = 0.0
    if mcq_items:
        weighted += mcq_ratio * ROUND2_SECTION_WEIGHTS["mcq"]
        section_weight_total += ROUND2_SECTION_WEIGHTS["mcq"]
    if coding_items:
        weighted += coding_ratio * ROUND2_SECTION_WEIGHTS["coding"]
        section_weight_total += ROUND2_SECTION_WEIGHTS["coding"]

    if section_weight_total <= 0:
        return 0.0
    return round((weighted / section_weight_total) * 100.0, 2)


def round2_weight_config() -> dict:
    return {
        "mcq_tiers": dict(ROUND2_MCQ_TIER_WEIGHTS),
        "sections": dict(ROUND2_SECTION_WEIGHTS),
        "formula": "tier-normalized",
    }


# --------------------------------------------------------------------------
# Round 2 Technical Assessment Policy
# --------------------------------------------------------------------------

# One source of truth for the quiz pass/review cut-offs. The submission path
# (quiz_service) and the shared Round 2/3 report endpoint both read these, so a
# candidate never sees two different verdicts for the same score.
ROUND2_PASS_MARK = 80.0
ROUND2_REVIEW_THRESHOLD = 50.0


# --------------------------------------------------------------------------
# Round 3 Spoken HR Evaluation Configuration & Deterministic Scoring
# --------------------------------------------------------------------------

ROUND3_DIMENSION_WEIGHTS = {
    "relevance": 0.40,
    "clarity": 0.30,
    "behavioral": 0.30,
}

# Minimum score for a completed Round 3 interview to count as passed. This is
# also the AI "Advance" threshold so the badge, stored pass mark, and
# recommendation cannot disagree.
ROUND3_PASS_MARK = 65.0

ROUND3_DECISION_THRESHOLDS = {
    "advance": ROUND3_PASS_MARK,
    "hold": 55.0,
}

ROUND3_THRESHOLD_REVIEW_MARGIN = 3.0  # Scores within ±3.0 of a decision threshold need human review

ROUND3_MIN_DURATION_SEC = 3.0
ROUND3_MIN_WORD_COUNT = 3


def round3_answers_have_unscored(answers: dict | None) -> bool:
    """True when a required, non-practice answer has no usable overall score."""
    if not isinstance(answers, dict):
        return False
    for answer in answers.values():
        if not isinstance(answer, dict):
            continue
        if answer.get("is_practice"):
            continue
        if str(answer.get("question_category") or "").lower() == "practice":
            continue
        scores = answer.get("scores")
        if not (isinstance(scores, dict) and scores.get("overall") is not None):
            return True
    return False


def round3_has_injection_attempt(answers: dict | None) -> bool:
    """True when any non-practice answer has a spoken prompt-injection flag."""
    if not isinstance(answers, dict):
        return False
    for answer in answers.values():
        if not isinstance(answer, dict):
            continue
        if answer.get("is_practice"):
            continue
        if str(answer.get("question_category") or "").lower() == "practice":
            continue
        if bool(answer.get("injection_attempt")):
            return True
        reasons = answer.get("review_reasons")
        if isinstance(reasons, list) and any(
            str(reason or "").strip().lower() == "injection_attempt"
            for reason in reasons
        ):
            return True
    return False


def derive_round3_recommendation(score: float | None, answers: dict | None = None) -> str:
    """Derives the deterministic Round 3 recommendation from the current policy.

    Scores inside the review margin of either decision threshold (55 and 65)
    are always a Hold, as is any session flagged for spoken prompt injection.
    """
    if score is None or round3_answers_have_unscored(answers) or round3_has_injection_attempt(answers):
        return "Hold"
    if not math.isfinite(float(score)):
        return "Hold"
    if is_round3_score_near_threshold(score):
        return "Hold"
    if score >= ROUND3_PASS_MARK:
        return "Advance"
    if score >= ROUND3_DECISION_THRESHOLDS["hold"]:
        return "Hold"
    return "Reject"


def normalize_round3_status(
    score: float | None,
    completed: bool,
    stored_status: str | None = None,
    final_decision: str | None = None,
) -> str:
    """Normalizes legacy/stale Round 3 statuses for display.

    A completed interview is never shown as Passed/Failed on the strength of
    its score. It stays "Under Review" until a recruiter records an explicit
    final decision. Rows written by the old score-derived logic therefore stop
    advertising a decision that nobody made.
    """
    if not completed:
        return stored_status or "Pending"
    decision = str(final_decision or "").strip()
    if decision in {"Passed", "Failed"}:
        return decision
    return "Under Review"


def compute_round3_overall_score(dimension_scores: dict[str, float]) -> float:
    """Computes a deterministic fixed weighted average of Round 3 dimension scores in Python."""
    def _finite_dim(key: str) -> float:
        try:
            val = float(dimension_scores.get(key, 0.0))
        except (TypeError, ValueError):
            return 0.0
        return val if math.isfinite(val) else 0.0

    relevance = _finite_dim("relevance")
    clarity = _finite_dim("clarity")
    behavioral = _finite_dim("behavioral")

    overall = (
        relevance * ROUND3_DIMENSION_WEIGHTS["relevance"]
        + clarity * ROUND3_DIMENSION_WEIGHTS["clarity"]
        + behavioral * ROUND3_DIMENSION_WEIGHTS["behavioral"]
    )
    if not math.isfinite(overall):
        return 0.0
    return round(max(0.0, min(100.0, overall)), 1)


def is_round3_score_near_threshold(score: float | None) -> bool:
    """Returns True if the overall score falls within the margin of a decision threshold."""
    if score is None:
        return False
    for threshold in ROUND3_DECISION_THRESHOLDS.values():
        if abs(score - threshold) <= ROUND3_THRESHOLD_REVIEW_MARGIN:
            return True
    return False


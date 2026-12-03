from __future__ import annotations

from typing import Any, List, Optional
from pydantic import BaseModel, Field, field_validator


# --------------------------------------------------------------------------
# Round 1: Resume Evidence Extraction Output Schemas
# --------------------------------------------------------------------------

class SkillEvidenceItem(BaseModel):
    name: str = ""
    required: bool = False
    evidence: str = "missing"  # "listed" | "contextual" | "demonstrated" | "quantified" | "missing"
    contexts: List[str] = Field(default_factory=list)  # ["skills", "experience", "projects", "summary", "education"]
    evidence_text: str = ""
    confidence: float = 0.0
    flagged: bool = False
    evidence_verified: bool = True
    verification_issue: Optional[str] = None


class ExperienceRole(BaseModel):
    title: str = ""
    company: str = ""
    start: str = ""
    end: str = ""
    skills_used: List[str] = Field(default_factory=list)


class ExperienceEvidence(BaseModel):
    total_years: float = 0.0
    relevant_years: float = 0.0
    roles: List[ExperienceRole] = Field(default_factory=list)
    notes: str = ""


class EducationEvidence(BaseModel):
    degree_level: str = "unknown"  # "phd" | "master" | "bachelor" | "diploma" | "unknown"
    degree: str = ""
    fields: List[str] = Field(default_factory=list)
    certifications: List[str] = Field(default_factory=list)
    additional_qualifications: List[str] = Field(default_factory=list)


class ProjectEvidence(BaseModel):
    title: str = ""
    description: str = ""
    technologies: List[str] = Field(default_factory=list)
    architecture: List[str] = Field(default_factory=list)
    deployment: List[str] = Field(default_factory=list)
    metrics: List[str] = Field(default_factory=list)
    outcomes: List[str] = Field(default_factory=list)


class AtsEvidence(BaseModel):
    readable: bool = True
    sections_detected: List[str] = Field(default_factory=list)
    keyword_coverage: float = 0.0
    structure_issues: List[str] = Field(default_factory=list)
    notes: str = ""


class CategoryDetail(BaseModel):
    status: str = "Developing"  # "Strength" | "Developing" | "Gap"
    strengths: List[str] = Field(default_factory=list)
    weaknesses: List[str] = Field(default_factory=list)
    recommendations: List[str] = Field(default_factory=list)


class CategoryAnalysis(BaseModel):
    skills: CategoryDetail = Field(default_factory=CategoryDetail)
    experience: CategoryDetail = Field(default_factory=CategoryDetail)
    education: CategoryDetail = Field(default_factory=CategoryDetail)
    projects: CategoryDetail = Field(default_factory=CategoryDetail)
    presentation: CategoryDetail = Field(default_factory=CategoryDetail)


class SkillsGapAnalysis(BaseModel):
    high_priority_missing: List[str] = Field(default_factory=list)
    medium_priority_missing: List[str] = Field(default_factory=list)
    learning_roadmap: List[str] = Field(default_factory=list)


class FinalReport(BaseModel):
    executive_summary: str = ""
    category_analysis: CategoryAnalysis = Field(default_factory=CategoryAnalysis)
    skills_gap_analysis: SkillsGapAnalysis = Field(default_factory=SkillsGapAnalysis)
    experience_enhancement: List[str] = Field(default_factory=list)
    project_showcase_tips: List[str] = Field(default_factory=list)
    ats_optimization_checklist: List[str] = Field(default_factory=list)
    action_plan: List[str] = Field(default_factory=list)


class ResumeEvidenceExtractionOutput(BaseModel):
    """Structured output model for Round 1 resume semantic evidence extraction."""
    skills: List[SkillEvidenceItem] = Field(default_factory=list)
    experience: ExperienceEvidence = Field(default_factory=ExperienceEvidence)
    education: EducationEvidence = Field(default_factory=EducationEvidence)
    projects: List[ProjectEvidence] = Field(default_factory=list)
    ats: AtsEvidence = Field(default_factory=AtsEvidence)
    strengths: List[str] = Field(default_factory=list)
    weaknesses: List[str] = Field(default_factory=list)
    improvements: List[str] = Field(default_factory=list)
    recommendation_reasoning: str = ""
    final_report: FinalReport = Field(default_factory=FinalReport)
    confidence: float = 0.0


class ResumeEvidenceOnlyOutput(BaseModel):
    """Call A structured output: factual semantic evidence extraction only."""
    skills: List[SkillEvidenceItem] = Field(default_factory=list)
    experience: ExperienceEvidence = Field(default_factory=ExperienceEvidence)
    education: EducationEvidence = Field(default_factory=EducationEvidence)
    projects: List[ProjectEvidence] = Field(default_factory=list)
    ats: AtsEvidence = Field(default_factory=AtsEvidence)
    confidence: float = 0.0


class ResumeNarrativeReportOutput(BaseModel):
    """Call B structured output: strengths, weaknesses, and final report based on verified evidence."""
    strengths: List[str] = Field(default_factory=list)
    weaknesses: List[str] = Field(default_factory=list)
    improvements: List[str] = Field(default_factory=list)
    recommendation_reasoning: str = ""
    final_report: FinalReport = Field(default_factory=FinalReport)


# --------------------------------------------------------------------------
# Round 2: Technical Assessment & Coding Generation Output Schemas
# --------------------------------------------------------------------------

def _normalize_difficulty_label(value: Any) -> str:
    """Normalizes LLM difficulty labels to the lowercase contract.

    Models routinely return ``"Easy"`` / ``"MEDIUM"`` even though the schema
    documents lowercase values.  Tier selection is case-sensitive, so an
    unnormalized label silently discards a successful response.
    """
    label = str(value or "").strip().lower()
    if label in {"easy", "medium", "hard"}:
        return label
    if label in {"e", "beginner", "basic"}:
        return "easy"
    if label in {"m", "intermediate", "moderate"}:
        return "medium"
    if label in {"h", "advanced", "difficult"}:
        return "hard"
    return "medium"


class McqQuestionItem(BaseModel):
    # Every identity and content field is required. A rewrite that returns only
    # ``correct_index`` and ``explanation`` used to parse successfully, consume
    # the rejected slot and then fail the gate for having no question text and
    # zero options -- leaving no usable replacement for that slot. Omitting any
    # of these fields now rejects the response at the schema boundary.
    id: str
    difficulty: str  # "easy" | "medium" | "hard"
    points: int = 3
    topic: str = ""
    question: str
    options: List[str]
    # Required and bounded: a fabrication with no author key must fail
    # generation rather than default to option 0 and then match a blind answer
    # of 0, and an index outside the four options can never be the key.
    correct_index: int = Field(ge=0, le=3)
    explanation: str = ""

    @field_validator("id", "question", mode="before")
    @classmethod
    def require_non_empty_text(cls, value: Any) -> str:
        text = str(value or "").strip()
        if not text:
            raise ValueError("must be a non-empty string")
        return text

    @field_validator("options", mode="before")
    @classmethod
    def require_exactly_four_options(cls, value: Any) -> List[str]:
        if not isinstance(value, list) or len(value) != 4:
            raise ValueError("must contain exactly 4 options")
        cleaned: List[str] = []
        for option in value:
            text = str(option or "").strip()
            if not text:
                raise ValueError("options must be non-empty strings")
            cleaned.append(text)
        return cleaned

    @field_validator("difficulty", mode="before")
    @classmethod
    def normalize_difficulty(cls, value: Any) -> str:
        label = str(value or "").strip().lower()
        aliases = {
            "easy", "e", "beginner", "basic",
            "medium", "m", "intermediate", "moderate",
            "hard", "h", "advanced", "difficult",
        }
        if label not in aliases:
            raise ValueError("difficulty must be easy, medium, or hard")
        return _normalize_difficulty_label(label)


class StarterCode(BaseModel):
    javascript: str = ""
    python: str = ""
    java: str = ""
    cpp: str = ""
    c: str = ""


class ExampleItem(BaseModel):
    input: str = ""
    output: str = ""
    explanation: str = ""


class TestCaseItem(BaseModel):
    id: Any = 1
    description: str = ""
    input: Any = None
    expected: Any = None


class CodingChallengeItem(BaseModel):
    id: str = "code_1"
    type: str = "coding"
    difficulty: str = "easy"
    points: int = 12
    topic: str = ""
    title: str = ""
    description: str = ""
    constraints: List[str] = Field(default_factory=list)
    examples: List[ExampleItem] = Field(default_factory=list)
    starter_code: StarterCode = Field(default_factory=StarterCode)
    test_cases: List[TestCaseItem] = Field(default_factory=list)
    hidden_test_cases: List[TestCaseItem] = Field(default_factory=list)

    @field_validator("difficulty", mode="before")
    @classmethod
    def normalize_difficulty(cls, value: Any) -> str:
        return _normalize_difficulty_label(value)


class McqBatchGenerationOutput(BaseModel):
    """Structured output model for Call 1: 18 MCQs."""
    mcqs: List[McqQuestionItem] = Field(default_factory=list)


class ParameterSpec(BaseModel):
    name: str = "arg"
    # Supported: "int" | "str" | "bool" | "list[int]" | "list[str]".
    # Interval/pair data must use parallel list[int] parameters (e.g. starts/ends)
    # or a flat list[int]; nested lists and list[str] for numeric pairs are invalid.
    type: str = "int"


class FunctionSignatureSpec(BaseModel):
    function_name: str = "solution"
    parameters: List[ParameterSpec] = Field(default_factory=list)
    return_type: str = "int"  # "int" | "str" | "bool" | "list[int]" | "list[str]"
    order_matters: bool = True


class BaseTestCaseInput(BaseModel):
    description: str = ""
    input: List[Any] = Field(default_factory=list)


class CodingProblemSpec(BaseModel):
    id: str = "code_1"
    title: str = ""
    description: str = ""
    difficulty: str = "easy"  # "easy" | "medium"
    points: int = 12
    topic: str = ""
    constraints: List[str] = Field(default_factory=list)
    signature: FunctionSignatureSpec = Field(default_factory=FunctionSignatureSpec)
    reference_solution: str = ""  # Clean, executable Python reference solution
    examples: List[ExampleItem] = Field(default_factory=list)
    base_test_cases: List[BaseTestCaseInput] = Field(default_factory=list)

    @field_validator("difficulty", mode="before")
    @classmethod
    def normalize_difficulty(cls, value: Any) -> str:
        return _normalize_difficulty_label(value)


class CodingBatchGenerationOutput(BaseModel):
    """Structured output model for Call 2: 2 Coding Problems."""
    problems: List[CodingProblemSpec] = Field(default_factory=list)


class McqAnswerItem(BaseModel):
    # Required: a missing id must not silently become q_1 and satisfy the
    # blind-answer check for the wrong question.
    id: str
    # -1 means "no defensible option"; a missing index must never default to
    # option 0 and accidentally match an author key of 0.
    selected_index: int = -1
    reasoning: str = ""


class McqValidationOutput(BaseModel):
    """Structured output model for MCQ independent validation pass."""
    answers: List[McqAnswerItem] = Field(default_factory=list)


class McqReviewItem(BaseModel):
    """One independent review verdict for a generated MCQ.

    This is the content-quality gate, not a second answer key.  The reviewer
    sees the author's key and explanation, then has to accept the question as
    technically correct, unambiguous, on-role and correctly tagged for its
    slot.  Anything short of an explicit accept is treated as a rejection by
    the generator.
    """
    # Every field below fails closed on omission.  Defaulting to
    # accept/none/medium/0 previously let a review containing only an id and a
    # confidence pass a medium slot without a real verdict.
    #
    # Required: a review with no id cannot be tied to a question.  Pydantic
    # rejects the response instead of defaulting it to q_1 and approving the
    # wrong question; the caller also drops an explicit empty id.
    id: str
    verdict: str = "reject"  # "accept" | "reject"
    issue_type: str = "invalid"
    difficulty_vote: str = ""  # must be explicitly easy/medium/hard
    minimum_experience_years: Optional[float] = None
    confidence: float = 0.0
    reason: str = ""

    @field_validator("verdict", mode="before")
    @classmethod
    def normalize_verdict(cls, value: Any) -> str:
        label = str(value or "").strip().lower()
        if label in {"accept", "accepted", "pass", "ok", "approve"}:
            return "accept"
        if label in {"reject", "rejected", "fail", "flag"}:
            return "reject"
        return "reject"  # fail closed on an unrecognised verdict

    @field_validator("issue_type", mode="before")
    @classmethod
    def normalize_issue_type(cls, value: Any) -> str:
        label = str(value or "").strip().lower()
        allowed = {
            "none",
            "factual_error",
            "ambiguity",
            "internal_inconsistency",
            "wrong_explanation",
            "difficulty_mismatch",
            "off_role",
            "multiple_correct",
        }
        # An omitted or unrecognised issue type is not "none"; only an explicit
        # "none" lets a question through the gate.
        return label if label in allowed else "invalid"

    @field_validator("difficulty_vote", mode="before")
    @classmethod
    def normalize_difficulty_vote(cls, value: Any) -> str:
        label = str(value or "").strip().lower()
        return label if label in {"easy", "medium", "hard"} else ""


class McqReviewOutput(BaseModel):
    """Structured output model for the MCQ content review pass."""
    reviews: List[McqReviewItem] = Field(default_factory=list)


class AssessmentGenerationOutput(BaseModel):
    """Structured output model for Round 2 dynamic technical assessment generation."""
    mcqs: List[McqQuestionItem] = Field(default_factory=list)
    coding: List[CodingChallengeItem] = Field(default_factory=list)


# --------------------------------------------------------------------------
# Round 3: Spoken HR Interview Evaluation Output Schemas
# --------------------------------------------------------------------------

class SpokenHRScores(BaseModel):
    relevance: float = 0.0
    clarity: float = 0.0
    behavioral: float = 0.0
    overall: Optional[float] = None  # Ignored; Python computes authoritative overall score


# Backwards compatibility alias
HRScores = SpokenHRScores


class HRDeliveryMetrics(BaseModel):
    speaking_pace: str = "Optimal (125 WPM)"
    word_count: int = 0
    wpm: float = 0.0
    confidence_score: float = Field(default=85.0, description="Display-only metric, never used in evaluation decisions")
    duration_sec: Optional[float] = None


class SpokenTranscriptionOutput(BaseModel):
    """Verbatim speech-to-text output for one recorded Round 3 answer.

    Transcription is its own stage so the stored transcript is the single
    source of truth for scoring, recruiter review and re-scoring; the
    evaluator never re-transcribes and never paraphrases what was said.
    """
    transcript: str = ""
    audible: bool = True
    language: str = "unknown"
    audio_quality: str = "good"
    notes: str = ""


class SpokenHREvaluationOutput(BaseModel):
    """Structured output model for Round 3 spoken HR speech transcription & evaluation.
    
    Fields are ordered: transcript, audible, evidence_quotes, reasoning, then scores,
    so that scores follow from the evidence and reasoning.
    """
    transcript: str = ""
    audible: bool = True
    evidence_quotes: List[str] = Field(default_factory=list)
    reasoning: str = ""
    scores: SpokenHRScores = Field(default_factory=SpokenHRScores)
    injection_attempt: bool = False
    strengths: List[str] = Field(default_factory=list)
    improvements: List[str] = Field(default_factory=list)


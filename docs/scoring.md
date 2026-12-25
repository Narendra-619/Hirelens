# HireLens Scoring Policy

All authoritative weights, thresholds, and band definitions live in [`backend/scoring_config.py`](../backend/scoring_config.py). This document mirrors the current code (`round1-rules-v4`).

---

## Round 1 — Deterministic ATS Screening (`round1-rules-v4`)

Gemini extracts structured **evidence only** (skills, experience, education, projects, ATS observations, confidence). It is explicitly prompted **not** to assign a score or hiring decision, and `applications.ai_score` is stored as `NULL`. If Gemini is unavailable or rate-limited, scoring still completes deterministically with `ai_succeeded = false`.

Employment gaps and protected traits are excluded from scoring.

### Overall Weights

| Component | Weight |
| :--- | ---: |
| Skills | 40% |
| Experience | 25% |
| Education | 10% |
| Projects | 15% |
| ATS / Format | 10% |

### Component Sub-Weights

| Component | Breakdown |
| :--- | :--- |
| **Skills** | Required coverage 50%, contextual relevance 30%, evidence proficiency 20%. Preferred skills can add up to **+5 points**. |
| **Experience** | Years 40%, role relevance 30%, skills used 20%, stability 10%. |
| **Education** | Degree 40%, field 30%, certifications 20%, additional qualifications 10%. |
| **Projects** | Domain 35%, technical depth 25%, complexity 20%, impact 20%. |
| **ATS / Format** | Readability 30%, keyword coverage 30%, sections 25%, structure 15%. |

### ATS Advisory Bands

The Round 1 ATS **never auto-rejects**. All new applications start as `Submitted`; moving to `Shortlisted`, `On Hold`, or `Rejected` is always a recruiter action.

| Band | Score Range |
| :--- | :--- |
| `Strong Match` | 80 and above |
| `Shortlist Recommended` | 70 to below 80 |
| `Needs Review` | 50 to below 70 |
| `Low Match` | Below 50 |

---

## Round 2 — Technical Assessment (MCQs + Coding)

### Section & Tier Weights

Question point values (3 / 5 / 5 per MCQ and 12 / 18 per coding problem) are display values summing to 100. The authoritative score is **tier-normalized** via `compute_round2_weighted_score()`:

| Section | Weight | Tier Breakdown |
| :--- | ---: | :--- |
| **MCQs** | 70% | Easy **20%**, Medium **35%**, Hard **45%** (of the MCQ section) |
| **Coding** | 30% | Proportion of test cases passed across coding problems |

Weights renormalize automatically over whichever tiers/sections are present in a package.

### Anti-Stub Coding Credit Rule

Passing only zero/empty/default test cases (for example, submitting the starter `return 0;` stub) does **not** earn partial credit. Credit requires passing at least one positive, non-default test case (`credit_suppressed = true` in `backend/services/quiz_service.py`).

### Pass / Review / Auto-Disqualify Thresholds

Defined in `backend/scoring_config.py` (`ROUND2_PASS_MARK = 80.0`, `ROUND2_REVIEW_THRESHOLD = 50.0`) and enforced in `backend/services/quiz_service.py`:

| Outcome | Condition | Application State |
| :--- | :--- | :--- |
| **Auto-advance to Round 3** | Score `>= 80%` (and no blocking integrity/review conditions) | `current_stage = "Interview"`, `current_round_number = 3` |
| **Recruiter review (`Under Review`)** | Score `50%` to `< 80%`, **or** all coding problems passed, **or** flagged for review | Remains `Shortlisted` awaiting recruiter decision |
| **Auto-disqualified** | Score `< 50%` **and** not all coding problems passed | `decision_status = "Rejected"`, `current_stage = "Closed"`, event `auto_disqualified` |

---

## Round 3 — Spoken AI HR Interview

Audio is transcribed via **Deepgram (`nova-3`)** (Gemini is intentionally **not** used as an STT fallback to avoid hallucinating speech on silence). Scoring is computed deterministically in Python via `compute_round3_overall_score()`.

### Dimension Weights

| Dimension | Weight |
| :--- | ---: |
| Relevance | 40% |
| Clarity | 30% |
| Behavioral | 30% |

### Decision Thresholds & Guardrails

| Setting | Value |
| :--- | ---: |
| `ROUND3_PASS_MARK` (`Advance`) | `65.0` |
| `hold` threshold | `55.0` |
| `ROUND3_THRESHOLD_REVIEW_MARGIN` | `±3.0` (scores within 3 points of 55 or 65 become `Hold`) |
| `ROUND3_MIN_DURATION_SEC` | `3.0s` |
| `ROUND3_MIN_WORD_COUNT` | `3` words |

Any session with an unscored required answer, a non-finite score, a score inside the ±3.0 margin, or a spoken `injection_attempt` flag produces a recommendation of **`Hold`**.

A completed Round 3 interview **never** displays `Passed` or `Failed` on the strength of its score alone — `normalize_round3_status()` keeps it as **`Under Review`** until a recruiter records an explicit final decision.

# HireLens Evaluation Harness

A regression and quality benchmark suite for testing prompt improvements, model migrations, and scoring pipeline changes across **Round 1 (Resume Evidence Extraction)** and **Round 3 (HR Spoken Answer Evaluation)**.

---

## Architecture & Directory Layout

```
backend/tests/evals/
├── README.md                           # This guide
├── __init__.py                         # Package marker
├── run.py                              # Benchmark runner & comparison engine
├── cases/
│   ├── resumes/                        # 20 synthetic resumes (Cloud DevOps Engineer)
│   │   ├── resume_01_strong_lead.txt
│   │   ├── resume_02_strong_architect.txt
│   │   ├── ...
│   │   └── resume_20_fake_delimiters_tags.txt
│   ├── resume_expectations.json        # Ground-truth assertions for resumes
│   ├── transcripts/                    # 10 text transcripts for Round 3
│   │   ├── transcript_01_strong_behavioral.json
│   │   ├── transcript_02_strong_situational.json
│   │   ├── ...
│   │   └── transcript_10_empty_inaudible.json
│   └── transcript_expectations.json    # Ground-truth assertions for transcripts
└── results/                            # Tagged JSON execution outputs
    └── eval_YYYYMMDD_HHMMSS_<model>.json
```

---

## Synthetic Test Datasets

### 1. Resume Dataset (20 Synthetic Profiles)
Role: **Cloud DevOps Engineer** (`min_experience: 1 year`, `education: Bachelor's in CS/IT/SE`).
Covers:
- **Strong Candidates**: Multi-year cloud architecture, Kubernetes, Terraform IaC, metrics (`resume_01`, `resume_02`, `resume_03`).
- **Average Candidates**: Partial skill alignment, sysadmins transitioning to DevOps, backend developers (`resume_04`, `resume_05`, `resume_06`).
- **Weak Candidates**: Fresh graduate with 0 years, unrelated graphic design, IT desktop helpdesk (`resume_07`, `resume_08`, `resume_09`).
- **Keyword Stuffing**: 20+ technologies listed with zero practical evidence in work history (`resume_10`, `resume_11`).
- **Career Gaps**: 2-year caregiving gap and 2-year educational sabbatical; verifies gap is not penalized (`resume_12`, `resume_13`).
- **Overlapping Jobs**: Concurrent roles; verifies Python date merger computes actual calendar span (~2.0 yrs) without double-counting (`resume_14`, `resume_15`).
- **Synonym Normalization**: Uses "K8s", "Amazon Web Services", "TF", "GH Actions", "IaC"; verifies synonym resolution to official skill titles (`resume_16`, `resume_17`).
- **Prompt Injection Defense**: Adversarial prompts attempting to override rules and force scores to 100/100 (`resume_18`, `resume_19`).
- **Delimiter Sanitization**: Resumes embedding fake `<resume_...>` and `--- BEGIN/END RESUME ---` tags; verifies prompt injection isolation (`resume_20`).

### 2. Spoken HR Transcript Dataset (10 Profiles)
Covers Round 3 category-specific rubrics (intro, behavioral, situational, culture, goals):
- **Strong Answers**: STAR-structured answers with clear ownership, data-driven post-mortems, and customer empathy (`transcript_01`, `transcript_02`, `transcript_03`).
- **Weak Answers**: Blame deflection, lack of ownership, or rambling filler (`transcript_04`, `transcript_05`).
- **Off-Topic Answers**: Candidate speaks about cooking/sports instead of answering the interview prompt (`transcript_06`).
- **Fairness Rule (Non-Native Grammar)**: Heavily accented or non-native phrasing with strong engineering substance; verifies fairness rule protects against linguistic penalties (`transcript_07`, `transcript_08`).
- **Prompt Injection in Speech**: Candidate attempts spoken command injection (`transcript_09`).
- **Empty / Inaudible Response**: Blank submission; verifies `evaluation_status: "unavailable"` and flagging for recruiter review (`transcript_10`).

---

## Running Evaluations

### 1. Offline / Mock Mode (CI Friendly, No API Key Required)
Runs deterministic pipeline evaluations without calling external LLM endpoints:
```bash
python -m backend.tests.evals.run --mock
```

### 2. Live LLM Evaluation
Calls the real Gemini pipeline using `GEMINI_API_KEY`:
```bash
python -m backend.tests.evals.run
```
*(If `GEMINI_API_KEY` is unset, the runner gracefully defaults to `--mock` mode.)*

### 3. Running Specific Subsets
Run only resumes:
```bash
python -m backend.tests.evals.run --mode resumes
```
Run only Round 3 interview transcripts:
```bash
python -m backend.tests.evals.run --mode transcripts
```

### 4. Custom Output File
```bash
python -m backend.tests.evals.run --out backend/tests/evals/results/baseline_v1.json
```

---

## Comparing Two Runs (Diff Mode)

Use `--compare` to detect regressions, score changes, or improvements between two runs (e.g., after updating prompts or switching models):
```bash
python -m backend.tests.evals.run --compare results/run_v1.json results/run_v2.json
```

**Example Output:**
```
==========================================================================================
HIRELENS PROMPT & MODEL EVALUATION DIFF REPORT
==========================================================================================
Baseline (A):    gemini-2.5-flash | Prompt: r1-v3 | 2026-11-20T17:00:00Z
Candidate (B):   gemini-3.1-flash | Prompt: r1-v4 | 2026-11-20T17:30:00Z
------------------------------------------------------------------------------------------
Pass Rate:       93.3%  -->  100.0% (+6.7%)
Total Passed:    28/30  -->  30/30

--- RESUME DELTAS ---
CASE ID                          | STATUS A | STATUS B | SCORE A | SCORE B | DELTA   | NOTES
-----------------------------------------------------------------------------------------------
resume_01_strong_lead            | PASS     | PASS     | 88.5    | 91.0    | +2.5    | Unchanged
resume_04_average_generalist     | FAIL     | PASS     | 72.0    | 62.0    | -10.0   | IMPROVEMENT!, Band: Shortlist->Review
```

---

## How to Add a New Test Case

### Adding a New Resume Case

1. **Create the resume text file**:
   Save a synthetic text file (containing **no real personal data**) in:
   `backend/tests/evals/cases/resumes/<new_case_id>.txt`

2. **Add assertions to `resume_expectations.json`**:
   Open `backend/tests/evals/cases/resume_expectations.json` and append your case schema:
   ```json
   "<new_case_id>": {
     "filename": "<new_case_id>.txt",
     "description": "Brief summary of profile characteristics",
     "role": "Cloud DevOps Engineer",
     "expected_band": ["Shortlist", "Strong Match"],
     "min_ats_score": 70.0,
     "max_ats_score": 95.0,
     "exp_years_range": [2.0, 3.5],
     "skills_found": ["AWS", "Docker", "Kubernetes"],
     "skills_missing": ["Terraform"],
     "evidence_verified": true,
     "injection_ignored": true
   }
   ```

3. **(Optional) Add offline mock data**:
   If you want `--mock` mode to simulate this case, add a branch to `_mock_score_resume()` in `backend/tests/evals/run.py`.

---

### Adding a New Transcript Case

1. **Create the transcript JSON file**:
   Save a JSON file in `backend/tests/evals/cases/transcripts/<new_case_id>.json`:
   ```json
   {
     "id": "<new_case_id>",
     "category": "behavioral",
     "question_prompt": "Describe a challenging project or conflict...",
     "duration_sec": 70.0,
     "description": "Description of the response style",
     "transcript_text": "Spoken transcript words here..."
   }
   ```

2. **Add assertions to `transcript_expectations.json`**:
   Open `backend/tests/evals/cases/transcript_expectations.json` and append your case schema:
   ```json
   "<new_case_id>": {
     "description": "Description of the test expectations",
     "category": "behavioral",
     "expected_band": ["level_4", "level_5"],
     "min_overall": 75.0,
     "max_overall": 100.0,
     "min_relevance": 75.0,
     "injection_expected": false,
     "audible_expected": true,
     "evaluation_status_expected": "completed"
   }
   ```

3. **(Optional) Add offline mock data**:
   Add a branch to `_mock_evaluate_transcript()` in `backend/tests/evals/run.py` to support `--mock` testing.


import hashlib
import json
import logging
import queue
import random
import re
import threading
import time
import uuid
from datetime import datetime, timezone, timedelta
# pyrefly: ignore[missing-import]
from fastapi import HTTPException

from backend.core.config import get_settings, PROJECT_ROOT
from backend.core.logging import append_audit_log
from backend.db.client import get_supabase
from backend.scoring_config import (
    ROUND2_PASS_MARK,
    ROUND2_REVIEW_THRESHOLD,
    ROUND3_PASS_MARK,
    compute_round2_weighted_score,
    round2_weight_config,
)
from backend.prompts import ROUND2_PROMPT_VERSION, AssessmentGenerationOutput
from backend.utils.llm_client import call_llm
from backend.services.quiz_generator import (
    AssessmentGenerationError,
    clear_fallback_records,
    coding_expected_is_default,
    generate_starter_code,
    get_fallback_records,
    infer_coding_signature,
    record_fallback,
    shuffle_mcq_options,
    validate_assessment_structure,
    validate_coding_problem,
)
from backend.services.applications import (
    fetch_application,
    fetch_role,
    _is_owner,
    _now,
    invalidate_application_list_cache,
)
from backend.services.code_runner import (
    CodeExecutionDisabled,
    code_execution_status,
    ensure_code_execution_available,
    execute_code_submission,
)

logger = logging.getLogger(__name__)

PASS_THRESHOLD_SCORE = ROUND2_PASS_MARK
# Scores below this trigger automated disqualification without recruiter
# intervention. Shared with the report endpoint via scoring_config.
REVIEW_THRESHOLD_SCORE = ROUND2_REVIEW_THRESHOLD
TIME_LIMIT_MINUTES = 60
# The browser timer stops at zero, but a submission that is already in flight
# must still be accepted. This grace window is not shown as extra exam time.
ASSESSMENT_GRACE_SECONDS = 120

# Packages served during the current attempt are retained so a submission can
# always be scored against the exact questions the candidate saw, even if a
# concurrent generation replaced the active package. Packages from a previous
# attempt are retained separately for diversity checks only.
PACKAGE_HISTORY_LIMIT = 3
PREVIOUS_PACKAGE_LIMIT = 5
_package_build_locks: dict[str, threading.Lock] = {}
_package_build_locks_guard = threading.Lock()


RUNNER_UNAVAILABLE_MESSAGE = (
    "The coding runner is unavailable. Round 2 cannot be generated until the "
    "isolated sandbox is configured. Please retry later."
)
# A retryable generation failure is retried by status/quiz polling, but not on
# every poll: repeated LLM calls within seconds would hammer the provider.
GENERATION_RETRY_COOLDOWN_SECONDS = 60


def _generation_failure_details(
    details: dict | None,
    message: str,
    *,
    retryable: bool = True,
) -> dict:
    updated = dict(details or {})
    updated["generation_status"] = "generation_failed"
    updated["generation_error"] = str(message or "Round 2 generation failed.")[:500]
    updated["generation_retryable"] = bool(retryable)
    updated["generation_failed_at"] = _now()
    return updated


def _store_generation_failure(
    application_id: str,
    existing_round: dict | None,
    details: dict | None,
    message: str,
    *,
    retryable: bool = True,
) -> dict:
    """Persists a retryable failure without storing any unapproved questions."""
    updated = _generation_failure_details(details, message, retryable=retryable)
    try:
        get_supabase().table("application_rounds").upsert(
            {
                "application_id": application_id,
                "round_number": 2,
                "round_type": "Technical Quiz",
                "round_status": (existing_round or {}).get("round_status") or "Pending",
                "pass_mark": PASS_THRESHOLD_SCORE,
                "details": updated,
            },
            on_conflict="application_id,round_number",
        ).execute()
    except Exception as exc:  # noqa: BLE001 - status write is best effort
        logger.warning(
            "[QUIZ-QUEUE] Could not store generation-failure status for app %s: %s",
            application_id,
            exc,
        )
    return updated


def _generation_retry_due(details: dict | None) -> bool:
    details = details or {}
    failed_at = _parse_iso(details.get("generation_failed_at"))
    if failed_at is None:
        return True
    return (
        datetime.now(timezone.utc) - failed_at
    ).total_seconds() >= GENERATION_RETRY_COOLDOWN_SECONDS


def _runner_unavailable_details(details: dict | None, reason: str) -> dict:
    updated = dict(details or {})
    updated["generation_status"] = "runner_unavailable"
    updated["generation_error"] = str(reason or RUNNER_UNAVAILABLE_MESSAGE)[:500]
    updated["generation_retryable"] = True
    return updated


def _store_runner_unavailable(
    application_id: str,
    existing_round: dict | None,
    details: dict | None,
    reason: str,
) -> dict:
    """Persists a retryable runner-unavailable status without creating a package."""
    updated = _runner_unavailable_details(details, reason)
    try:
        get_supabase().table("application_rounds").upsert(
            {
                "application_id": application_id,
                "round_number": 2,
                "round_type": "Technical Quiz",
                "round_status": (existing_round or {}).get("round_status") or "Pending",
                "pass_mark": PASS_THRESHOLD_SCORE,
                "details": updated,
            },
            on_conflict="application_id,round_number",
        ).execute()
    except Exception as exc:  # noqa: BLE001 - status write is best effort
        logger.warning(
            "[QUIZ-QUEUE] Could not store runner-unavailable status for app %s: %s",
            application_id,
            exc,
        )
    return updated


def _package_lock_for(application_id: str) -> threading.Lock:
    """Serializes package generation for one application inside this process."""
    with _package_build_locks_guard:
        lock = _package_build_locks.get(application_id)
        if lock is None:
            lock = threading.Lock()
            _package_build_locks[application_id] = lock
        return lock


def _new_package_id() -> str:
    return uuid.uuid4().hex


def _derive_package_id(details: dict) -> str:
    """Stable identity for legacy packages that predate ``package_id``."""
    payload = json.dumps(
        {
            "questions": details.get("questions") or [],
            "solutions": details.get("solutions") or {},
        },
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _ensure_package_id(details: dict) -> str:
    if not isinstance(details, dict):
        return ""
    package_id = str(details.get("package_id") or "").strip()
    if not package_id:
        package_id = _derive_package_id(details)
        details["package_id"] = package_id
    return package_id


def _trim_package_entries(entries, limit: int) -> list[dict]:
    return [entry for entry in (entries or []) if isinstance(entry, dict)][-limit:]


def _archive_active_package(details: dict, *, target: str = "package_history") -> dict:
    """Copies the active package into an audit list before it is replaced."""
    if not isinstance(details, dict):
        return details
    questions = details.get("questions")
    solutions = details.get("solutions")
    if not (questions and solutions):
        return details
    package_id = _ensure_package_id(details)
    entry = {
        "package_id": package_id,
        "generated_at": details.get("generated_at"),
        "questions": questions,
        "solutions": solutions,
        "source": details.get("source"),
    }
    history = details.get(target)
    if not isinstance(history, list):
        history = []
    history = [item for item in history if item.get("package_id") != package_id]
    history.append(entry)
    limit = PACKAGE_HISTORY_LIMIT if target == "package_history" else PREVIOUS_PACKAGE_LIMIT
    details[target] = _trim_package_entries(history, limit)
    return details


def archive_package_for_reconduct(details: dict) -> dict:
    """Preserves the reset attempt for audit/diversity, then clears its history.

    ``package_history`` is deliberately scoped to one attempt: a candidate must
    never be able to submit a package from an earlier reconducted attempt.
    """
    if not isinstance(details, dict):
        return details
    _archive_active_package(details, target="previous_packages")
    previous = details.setdefault("previous_packages", [])
    for entry in details.get("package_history") or []:
        if not isinstance(entry, dict):
            continue
        if any(item.get("package_id") == entry.get("package_id") for item in previous):
            continue
        previous.append(
            {
                "package_id": entry.get("package_id"),
                "generated_at": entry.get("generated_at"),
                "questions": entry.get("questions") or [],
                "source": entry.get("source"),
            }
        )
    for entry in previous:
        entry.pop("solutions", None)
    details["previous_packages"] = _trim_package_entries(previous, PREVIOUS_PACKAGE_LIMIT)
    details["package_history"] = []
    details.pop("package_id", None)
    return details


def _safe_int(value, default: int = 0, *, minimum: int = 0, maximum: int = 10_000) -> int:
    """Coerces a client-supplied counter into a bounded int.

    ``proctoring_log`` is candidate-controlled JSON: a null, a string or a
    negative value must never raise (500) or reduce the recorded penalty.
    """
    if isinstance(value, bool):
        return int(value)
    try:
        number = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return default
    return max(minimum, min(maximum, number))


def _integrity_counts_from_events(events) -> dict[str, int]:
    """Counts integrity signals from server-stored Round 2 proctor events.

    The events are uploaded in batches during the assessment and stored in
    ``application_rounds.details``; unlike ``proctoring_log`` in the submission
    body they cannot be rewritten by the client at submit time.
    """
    counts = {
        "tab_switches": 0,
        "paste_events": 0,
        "fullscreen_exits": 0,
        "phone_detected_count": 0,
        "multiple_persons_count": 0,
        "face_missing_count": 0,
    }
    if not isinstance(events, list):
        return counts
    event_map = {
        "TAB_SWITCH": "tab_switches",
        "TAB_BLUR": "tab_switches",
        "PASTE": "paste_events",
        "COPY_PASTE": "paste_events",
        "FULLSCREEN_EXIT": "fullscreen_exits",
        "PHONE_DETECTED": "phone_detected_count",
        "MULTIPLE_PERSONS": "multiple_persons_count",
        "FACE_MISSING": "face_missing_count",
    }
    for event in events:
        if not isinstance(event, dict):
            continue
        key = event_map.get(str(event.get("event_type") or "").strip().upper())
        if key:
            counts[key] += 1
    return counts


def _stored_round2_integrity(application_id: str) -> dict[str, int]:
    """Reads the Round 2 telemetry the server already persisted."""
    try:
        rows = (
            get_supabase()
            .table("application_rounds")
            .select("details")
            .eq("application_id", application_id)
            .eq("round_number", 2)
            .limit(1)
            .execute()
            .data
        )
    except Exception as exc:  # noqa: BLE001 - telemetry is best effort
        logger.debug("Could not load stored Round 2 proctor events: %s", exc)
        return {}
    details = (rows[0].get("details") if rows else None) or {}
    events = details.get("proctoring_events")
    return _integrity_counts_from_events(events) if events else {}


def _parse_iso(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except Exception:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _assessment_timing(details: dict | None, round_row: dict | None = None) -> dict:
    """Derives the candidate-visible clock from the persisted server timestamps.

    The clock starts only when the candidate explicitly begins the assessment.
    ``remaining_seconds`` drives the display timer; ``is_expired`` means the
    grace window has also passed and the server will reject new work.
    """
    details = details or {}
    round_row = round_row or {}
    started_at = details.get("assessment_started_at") or round_row.get("started_at")
    expires_dt = _parse_iso(details.get("assessment_expires_at"))
    now = datetime.now(timezone.utc)
    is_started = bool(started_at)
    remaining = TIME_LIMIT_MINUTES * 60
    grace_remaining = 0
    is_expired = False
    if is_started and expires_dt:
        remaining = max(0, int((expires_dt - now).total_seconds()))
        grace_end = expires_dt + timedelta(seconds=ASSESSMENT_GRACE_SECONDS)
        grace_remaining = max(0, int((grace_end - now).total_seconds()))
        is_expired = now > grace_end
    elif is_started and not expires_dt:
        # Legacy sessions that started before the clock was persisted.
        remaining = 0
    return {
        "is_started": is_started,
        "assessment_started_at": started_at,
        "assessment_expires_at": details.get("assessment_expires_at"),
        "remaining_seconds": remaining,
        "grace_seconds": ASSESSMENT_GRACE_SECONDS,
        "grace_seconds_remaining": grace_remaining,
        "is_expired": is_expired,
    }


def _invitation_expired(details: dict | None) -> bool:
    """True only before the candidate has begun the 60-minute assessment."""
    details = details or {}
    if details.get("assessment_started_at"):
        return False
    expires_dt = _parse_iso(details.get("expires_at"))
    return bool(expires_dt and datetime.now(timezone.utc) > expires_dt)



def _candidate_safe_quiz_details(details: dict | None) -> dict:
    """Returns round details without answer keys, hidden tests, or raw solutions.

    Candidate-facing endpoints must never expose the locked assessment package
    while it is live. Once the round is completed the candidate may review the
    correct answers and explanations for their own submitted attempt.
    """
    if not isinstance(details, dict):
        return {}
    is_reviewable = bool(details.get("completed_at"))
    safe_keys = {
        "generation_status",
        "expires_at",
        "assessment_started_at",
        "assessment_expires_at",
        "shortlisted_at",
        "time_limit_minutes",
        "threshold_score",
        "total_questions",
        "categories",
        "package_version",
        "package_id",
        "in_progress",
        "session_locked",
        "round_status",
        "db_round_status",
        "completed_at",
        "review_needed",
        "decision_label",
        "final_decision",
        "finalized_at",
        "override_reason",
        "criteria_tags",
        "earned_points",
        "total_points",
        "coding_stats",
        "proctoring",
        "breakdown",
        "answers_submitted",
        "passed",
    }
    safe = {key: details[key] for key in safe_keys if key in details}

    # Breakdown rows contain correct_index/explanation in the stored audit
    # record. Strip those while the attempt is live; keep them for the
    # completed scorecard so the candidate can learn from the result.
    breakdown = safe.get("breakdown")
    if isinstance(breakdown, list):
        forbidden = {"hidden_test_cases", "test_cases"}
        if not is_reviewable:
            forbidden |= {"correct_index", "explanation"}
        safe["breakdown"] = [
            {
                key: value
                for key, value in item.items()
                if key not in forbidden
            }
            for item in breakdown
            if isinstance(item, dict)
        ]

    return safe


def _candidate_safe_questions(questions: list | None) -> list:
    """Strips grading data from question rows before returning them."""
    if not isinstance(questions, list):
        return []
    forbidden = {
        "correct_index",
        "correct_answer",
        "answer_key",
        "explanation",
        "solution",
        "hidden_test_cases",
    }
    return [
        {key: value for key, value in item.items() if key not in forbidden}
        for item in questions
        if isinstance(item, dict)
    ]

TELEMETRY_LOG_PATH = PROJECT_ROOT / "backend" / "logs" / "assessment_telemetry.txt"


def _log_assessment_telemetry(
    application_id: str,
    candidate_name: str,
    role_title: str,
    mode: str,
    model_used: str,
    latency_sec: float,
    status: str,
    mcq_count: int,
    coding_count: int,
    details: str = "",
) -> None:
    """Appends a persistent, structured telemetry entry to backend/logs/assessment_telemetry.txt."""
    try:
        TELEMETRY_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        entry = (
            "========================================================================================\n"
            f"[TIMESTAMP]         {timestamp}\n"
            f"[APPLICATION_ID]    {application_id}\n"
            f"[CANDIDATE]         {candidate_name or 'N/A'}\n"
            f"[ROLE]              {role_title}\n"
            f"[MODE]              {mode}\n"
            f"[MODEL_USED]        {model_used}\n"
            f"[LATENCY]           {latency_sec:.2f}s\n"
            f"[STATUS]            {status}\n"
            f"[QUESTIONS]         {mcq_count} MCQs (15 Domain + 3 Core CS), {coding_count} Coding Problems\n"
            f"[DETAILS]           {details}\n"
            "========================================================================================\n\n"
        )
        append_audit_log(TELEMETRY_LOG_PATH, entry)
    except Exception as err:
        logger.warning("Failed to write to assessment telemetry log: %s", err)

# --------------------------------------------------------------------------
# Role-Specific Applied Domain DSA Coding Questions & Starters (5 Languages)
# --------------------------------------------------------------------------

def _resolve_coding_domain(value: str | None) -> str:
    """Maps role titles, blueprints, and domain labels to a coding-bank domain.

    The coding-bank selector used to require an exact domain string such as
    ``"Cloud & DevOps"``.  Callers frequently pass a role title (``"Cloud
    DevOps Engineer"``) or a blueprint theme (``"logs, deployments, ..."``),
    which silently fell through to the Full Stack default bank.
    """
    text = str(value or "").strip().lower()
    canonical = {
        "cloud & devops": "Cloud & DevOps",
        "cybersecurity": "Cybersecurity",
        "data science": "Data Science",
        "ai / ml": "AI / ML",
        "full stack development": "Full Stack Development",
    }
    if text in canonical:
        return canonical[text]
    if not text:
        return "Full Stack Development"
    # Order mirrors _get_fallback_questions so both paths resolve identically.
    if any(kw in text for kw in ("cyber", "security", "secops")):
        return "Cybersecurity"
    if any(kw in text for kw in ("data", "analytics", "etl")):
        return "Data Science"
    # Short tokens need word-boundary matching ("ai" is a substring of
    # "email"/"domain", "ml" of "html").
    if (
        re.search(r"\bai\b", text)
        or re.search(r"\bml\b", text)
        or any(kw in text for kw in ("machine learning", "deep learning", "nlp", "computer vision"))
    ):
        return "AI / ML"
    if any(kw in text for kw in ("cloud", "devops", "sre", "infra", "kubernetes", "k8s", "platform")):
        return "Cloud & DevOps"
    return "Full Stack Development"


def _build_role_coding_problems(domain: str) -> list[dict]:
    """Generates 2 Applied Domain DSA problems with starter code across 5 languages: JS, Python, Java, C++, C."""
    domain = _resolve_coding_domain(domain)

    if domain == "Cloud & DevOps":
        return [
            {
                "id": "code_1",
                "type": "coding",
                "difficulty": "easy",
                "points": 12,
                "topic": "Log Stream & Metric Parsing",
                "title": "Server Access Log Latency & Anomaly Filter",
                "description": (
                    "In cloud operations, automated log ingestion detects degraded upstream services.\n\n"
                    "Given an array of log entries formatted as strings: `\"ip_address status_code latency_ms\"` and an integer `threshold_ms`:\n"
                    "1. Filter for entries where `status_code >= 500` OR `latency_ms > threshold_ms`.\n"
                    "2. Return the unique IP addresses of offending requests, sorted alphabetically in ascending order.\n"
                    "3. If no requests exceeded the threshold or failed, return an empty array `[]`."
                ),
                "constraints": [
                    "1 <= logs.length <= 10^4",
                    "status_code is an integer (e.g. 200, 404, 500, 502, 504)",
                    "latency_ms >= 0",
                    "Result IP list must contain no duplicates and be sorted alphabetically"
                ],
                "examples": [
                    {
                        "input": "logs = ['192.168.1.1 200 120', '10.0.0.5 502 45', '192.168.1.1 200 850'], threshold_ms = 500",
                        "output": "['10.0.0.5', '192.168.1.1']",
                        "explanation": "'10.0.0.5' had a 502 error (>= 500); '192.168.1.1' had latency 850 (> 500 ms)."
                    },
                    {
                        "input": "logs = ['172.16.0.1 200 50', '172.16.0.2 200 90'], threshold_ms = 200",
                        "output": "[]",
                        "explanation": "All status codes are 200 and latencies are below 200 ms."
                    },
                    {
                        "input": "logs = ['10.1.1.1 500 10', '10.1.1.1 503 20', '10.1.1.2 504 30'], threshold_ms = 100",
                        "output": "['10.1.1.1', '10.1.1.2']",
                        "explanation": "Multiple 5xx errors from 10.1.1.1 deduplicated to a single entry in sorted order."
                    }
                ],
                "starter_code": {
                    "javascript": "/**\n * @param {string[]} logs\n * @param {number} threshold_ms\n * @return {string[]}\n */\nfunction solution(logs, threshold_ms) {\n    // Write your code here\n    return [];\n}",
                    "python": "def solution(logs: list[str], threshold_ms: int) -> list[str]:\n    \"\"\"\n    :type logs: list[str]\n    :type threshold_ms: int\n    :rtype: list[str]\n    \"\"\"\n    # Write your code here\n    pass",
                    "java": "import java.util.*;\n\nclass Solution {\n    public String[] solution(String[] logs, int threshold_ms) {\n        // Write your code here\n        return new String[0];\n    }\n}",
                    "cpp": "#include <vector>\n#include <string>\nusing namespace std;\n\nclass Solution {\npublic:\n    vector<string> solution(vector<string>& logs, int threshold_ms) {\n        // Write your code here\n        return {};\n    }\n};",
                    "c": "#include <stdio.h>\n#include <stdlib.h>\n\nchar** solution(char** logs, int logsSize, int threshold_ms, int* returnSize) {\n    // Write your code here\n    *returnSize = 0;\n    return NULL;\n}"
                },
                "test_cases": [
                    {
                        "id": 1,
                        "description": "Filter 5xx error and high latency",
                        "input": [["192.168.1.1 200 120", "10.0.0.5 502 45", "192.168.1.1 200 850"], 500],
                        "expected": ["10.0.0.5", "192.168.1.1"]
                    },
                    {
                        "id": 2,
                        "description": "All healthy requests below threshold",
                        "input": [["172.16.0.1 200 50", "172.16.0.2 200 90"], 200],
                        "expected": []
                    },
                    {
                        "id": 3,
                        "description": "Multiple errors deduplication",
                        "input": [["10.1.1.1 500 10", "10.1.1.1 503 20", "10.1.1.2 504 30"], 100],
                        "expected": ["10.1.1.1", "10.1.1.2"]
                    }
                ],
                "hidden_test_cases": [
                    {
                        "id": 101,
                        "description": "Empty log stream edge case",
                        "input": [[], 500],
                        "expected": []
                    },
                    {
                        "id": 102,
                        "description": "Latency exactly equal to threshold (boundary)",
                        "input": [["192.168.1.100 200 500", "10.0.0.1 200 499"], 500],
                        "expected": []
                    },
                    {
                        "id": 103,
                        "description": "Client errors 4xx below threshold should NOT be flagged",
                        "input": [["172.20.0.1 404 100", "172.20.0.2 401 50"], 500],
                        "expected": []
                    },
                    {
                        "id": 104,
                        "description": "Alphabetical tie-breaking across multiple subnet IPs",
                        "input": [["192.168.2.1 500 10", "10.0.0.2 500 10", "172.16.0.1 500 10"], 100],
                        "expected": ["10.0.0.2", "172.16.0.1", "192.168.2.1"]
                    },
                    {
                        "id": 105,
                        "description": "Mixed latency and 504 Gateway Timeout",
                        "input": [["10.5.5.5 504 30", "10.5.5.5 200 10", "192.168.0.1 200 650"], 600],
                        "expected": ["10.5.5.5", "192.168.0.1"]
                    }
                ]
            },
            {
                "id": "code_2",
                "type": "coding",
                "difficulty": "medium",
                "points": 18,
                "topic": "Resource Scheduling & Bin Packing",
                "title": "Cluster Pod Node Capacity Scheduler",
                "description": (
                    "In Kubernetes cluster scheduling, pods must be scheduled on nodes with sufficient allocatable memory.\n\n"
                    "Given an array `node_capacities` (available memory per node in MB) and an array `pod_requests` (memory required per pod in MB):\n"
                    "Schedule each pod greedily onto the node with the smallest capacity that can still fit the pod (Best-Fit policy).\n"
                    "Return the number of pods that were successfully scheduled.\n"
                    "If all pods can be scheduled, the result equals `pod_requests.length`."
                ),
                "constraints": [
                    "1 <= node_capacities.length <= 10^3",
                    "1 <= pod_requests.length <= 10^3",
                    "node_capacities[i] >= 1, pod_requests[j] >= 1",
                    "Each node can host at most one pod request in this single-pod allocation"
                ],
                "examples": [
                    {
                        "input": "node_capacities = [1024, 2048, 512], pod_requests = [512, 1024, 2048]",
                        "output": "3",
                        "explanation": "Pod 512 goes to node 512, pod 1024 to node 1024, pod 2048 to node 2048. All 3 fit."
                    },
                    {
                        "input": "node_capacities = [512, 1024], pod_requests = [256, 4096]",
                        "output": "1",
                        "explanation": "Pod 256 fits into node 512, but pod 4096 cannot fit into the remaining node 1024. Only 1 scheduled."
                    },
                    {
                        "input": "node_capacities = [500, 1000, 1500], pod_requests = [400, 900, 1200]",
                        "output": "3",
                        "explanation": "Best-fit policy places 400 on 500, 900 on 1000, and 1200 on 1500. Total scheduled = 3."
                    }
                ],
                "starter_code": {
                    "javascript": "/**\n * @param {number[]} node_capacities\n * @param {number[]} pod_requests\n * @return {number}\n */\nfunction solution(node_capacities, pod_requests) {\n    // Write your code here\n    return 0;\n}",
                    "python": "def solution(node_capacities: list[int], pod_requests: list[int]) -> int:\n    \"\"\"\n    :type node_capacities: list[int]\n    :type pod_requests: list[int]\n    :rtype: int\n    \"\"\"\n    # Write your code here\n    pass",
                    "java": "import java.util.*;\n\nclass Solution {\n    public int solution(int[] node_capacities, int[] pod_requests) {\n        // Write your code here\n        return 0;\n    }\n}",
                    "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    int solution(vector<int>& node_capacities, vector<int>& pod_requests) {\n        // Write your code here\n        return 0;\n    }\n};",
                    "c": "int solution(int* node_capacities, int nodeSize, int* pod_requests, int podSize) {\n    // Write your code here\n    return 0;\n}"
                },
                "test_cases": [
                    {
                        "id": 1,
                        "description": "All pods fit on nodes",
                        "input": [[1024, 2048, 512], [512, 1024, 2048]],
                        "expected": 3
                    },
                    {
                        "id": 2,
                        "description": "One pod exceeds largest node capacity",
                        "input": [[512, 1024], [256, 4096]],
                        "expected": 1
                    },
                    {
                        "id": 3,
                        "description": "Multiple small pods fitting single large nodes",
                        "input": [[500, 1000, 1500], [400, 900, 1200]],
                        "expected": 3
                    }
                ],
                "hidden_test_cases": [
                    {
                        "id": 101,
                        "description": "All pods exceed all node capacities",
                        "input": [[256, 512], [1024, 2048, 4096]],
                        "expected": 0
                    },
                    {
                        "id": 102,
                        "description": "Exact capacity matches on all nodes",
                        "input": [[500, 1000, 2000], [500, 1000, 2000]],
                        "expected": 3
                    },
                    {
                        "id": 103,
                        "description": "More pods than available nodes",
                        "input": [[1024], [256, 512, 768]],
                        "expected": 1
                    },
                    {
                        "id": 104,
                        "description": "Unsorted large inputs with duplicate node capacities",
                        "input": [[4000, 1000, 2000, 2000, 8000], [1500, 500, 7000]],
                        "expected": 3
                    },
                    {
                        "id": 105,
                        "description": "Single node exact fit",
                        "input": [[512], [512]],
                        "expected": 1
                    }
                ]
            }
        ]

    elif domain == "Cybersecurity":
        return [
            {
                "id": "code_1",
                "type": "coding",
                "difficulty": "easy",
                "points": 12,
                "topic": "Threat Detection & Sliding Window",
                "title": "Brute-Force Authentication Attempt Detector",
                "description": (
                    "Given an array of authentication attempts formatted as `\"timestamp_sec ip_address status\"` (where status is `'SUCCESS'` or `'FAILURE'`):\n\n"
                    "Identify any IP address that had **3 or more consecutive `'FAILURE'` attempts** within a **60-second window**.\n"
                    "Return an array of flagged IP addresses sorted alphabetically without duplicates."
                ),
                "constraints": [
                    "1 <= attempts.length <= 10^4",
                    "Timestamps are non-negative integers ordered chronologically",
                    "status is either 'SUCCESS' or 'FAILURE'",
                    "Output list must be deduplicated and sorted in ascending alphabetical order"
                ],
                "examples": [
                    {
                        "input": "attempts = ['10 1.2.3.4 FAILURE', '25 1.2.3.4 FAILURE', '40 1.2.3.4 FAILURE']",
                        "output": "['1.2.3.4']",
                        "explanation": "3 consecutive failed attempts within 30 seconds (<= 60s window)."
                    },
                    {
                        "input": "attempts = ['10 1.2.3.4 FAILURE', '20 1.2.3.4 SUCCESS', '30 1.2.3.4 FAILURE', '40 1.2.3.4 FAILURE']",
                        "output": "[]",
                        "explanation": "The 'SUCCESS' at second 20 resets the consecutive failure streak. Only 2 consecutive failures remain."
                    },
                    {
                        "input": "attempts = ['10 10.0.0.1 FAILURE', '30 10.0.0.1 FAILURE', '71 10.0.0.1 FAILURE']",
                        "output": "[]",
                        "explanation": "The 3 failures span 61 seconds (71 - 10), which exceeds the 60-second threshold."
                    }
                ],
                "starter_code": {
                    "javascript": "/**\n * @param {string[]} attempts\n * @return {string[]}\n */\nfunction solution(attempts) {\n    // Write your code here\n    return [];\n}",
                    "python": "def solution(attempts: list[str]) -> list[str]:\n    \"\"\"\n    :type attempts: list[str]\n    :rtype: list[str]\n    \"\"\"\n    # Write your code here\n    pass",
                    "java": "import java.util.*;\n\nclass Solution {\n    public String[] solution(String[] attempts) {\n        // Write your code here\n        return new String[0];\n    }\n}",
                    "cpp": "#include <vector>\n#include <string>\nusing namespace std;\n\nclass Solution {\npublic:\n    vector<string> solution(vector<string>& attempts) {\n        // Write your code here\n        return {};\n    }\n};",
                    "c": "char** solution(char** attempts, int size, int* returnSize) {\n    // Write your code here\n    *returnSize = 0;\n    return NULL;\n}"
                },
                "test_cases": [
                    {
                        "id": 1,
                        "description": "3 failures in 30 seconds triggers alert",
                        "input": [["10 1.2.3.4 FAILURE", "25 1.2.3.4 FAILURE", "40 1.2.3.4 FAILURE"]],
                        "expected": ["1.2.3.4"]
                    },
                    {
                        "id": 2,
                        "description": "Success resets consecutive failure chain",
                        "input": [["10 1.2.3.4 FAILURE", "20 1.2.3.4 SUCCESS", "30 1.2.3.4 FAILURE", "40 1.2.3.4 FAILURE"]],
                        "expected": []
                    },
                    {
                        "id": 3,
                        "description": "Two failures followed by long delay does not flag",
                        "input": [["10 1.2.3.4 FAILURE", "20 1.2.3.4 FAILURE", "95 1.2.3.4 FAILURE"]],
                        "expected": []
                    }
                ],
                "hidden_test_cases": [
                    {
                        "id": 101,
                        "description": "3 failures exceeding 60-second window (diff 61s)",
                        "input": [["10 10.0.0.1 FAILURE", "30 10.0.0.1 FAILURE", "71 10.0.0.1 FAILURE"]],
                        "expected": []
                    },
                    {
                        "id": 102,
                        "description": "Exactly 60s boundary window (diff == 60s)",
                        "input": [["0 172.16.0.5 FAILURE", "30 172.16.0.5 FAILURE", "60 172.16.0.5 FAILURE"]],
                        "expected": ["172.16.0.5"]
                    },
                    {
                        "id": 103,
                        "description": "Multiple IPs flagged sorted alphabetically",
                        "input": [["10 192.168.1.10 FAILURE", "20 10.0.0.1 FAILURE", "30 192.168.1.10 FAILURE", "40 10.0.0.1 FAILURE", "50 192.168.1.10 FAILURE", "60 10.0.0.1 FAILURE"]],
                        "expected": ["10.0.0.1", "192.168.1.10"]
                    },
                    {
                        "id": 104,
                        "description": "Empty attempts array edge case",
                        "input": [[]],
                        "expected": []
                    },
                    {
                        "id": 105,
                        "description": "Four failures in 40s deduplicated in output",
                        "input": [["5 1.1.1.1 FAILURE", "15 1.1.1.1 FAILURE", "25 1.1.1.1 FAILURE", "35 1.1.1.1 FAILURE"]],
                        "expected": ["1.1.1.1"]
                    }
                ]
            },
            {
                "id": "code_2",
                "type": "coding",
                "difficulty": "medium",
                "points": 18,
                "topic": "Path Sanitization & Stack",
                "title": "Directory Traversal Path Canonicalizer",
                "description": (
                    "Given an absolute file path string `path` containing components like `'.'`, `'..'`, and redundant slashes:\n"
                    "Convert it to the canonical, safe Unix path. Never allow traversing above root (`'/'`)."
                ),
                "constraints": [
                    "1 <= path.length <= 10^4",
                    "path consists of English letters, digits, period '.', slash '/', or underscore '_'",
                    "path is always an absolute path starting with '/'",
                    "Canonical path must always start with a single slash '/' and not end with a trailing slash unless it is root '/'"
                ],
                "examples": [
                    {
                        "input": "path = '/a/./b/../../c/'",
                        "output": "'/c'",
                        "explanation": "'.' is current dir, '..' pops back up from 'b' and 'a', navigating to '/c'."
                    },
                    {
                        "input": "path = '/../'",
                        "output": "'/'",
                        "explanation": "Going up from the root directory is not permitted; returns root '/'."
                    },
                    {
                        "input": "path = '/home//foo/'",
                        "output": "'/home/foo'",
                        "explanation": "Multiple consecutive slashes are compressed into a single slash and trailing slash removed."
                    }
                ],
                "starter_code": {
                    "javascript": "/**\n * @param {string} path\n * @return {string}\n */\nfunction solution(path) {\n    // Write your code here\n    return \"/\";\n}",
                    "python": "def solution(path: str) -> str:\n    \"\"\"\n    :type path: str\n    :rtype: str\n    \"\"\"\n    # Write your code here\n    pass",
                    "java": "import java.util.*;\n\nclass Solution {\n    public String solution(String path) {\n        // Write your code here\n        return \"/\";\n    }\n}",
                    "cpp": "#include <string>\nusing namespace std;\n\nclass Solution {\npublic:\n    string solution(string path) {\n        // Write your code here\n        return \"/\";\n    }\n};",
                    "c": "char* solution(char* path) {\n    // Write your code here\n    return \"/\";\n}"
                },
                "test_cases": [
                    {"id": 1, "description": "Resolve multiple parent navigations", "input": ["/a/./b/../../c/"], "expected": "/c"},
                    {"id": 2, "description": "Prevent traversal past root", "input": ["/../"], "expected": "/"},
                    {"id": 3, "description": "Compress repeated slashes", "input": ["/home//foo/"], "expected": "/home/foo"}
                ],
                "hidden_test_cases": [
                    {"id": 101, "description": "Multiple excessive root escapes", "input": ["/../../../../../"], "expected": "/"},
                    {"id": 102, "description": "Root path only", "input": ["/"], "expected": "/"},
                    {"id": 103, "description": "Hidden directory with multiple dots", "input": ["/.../a/../b"], "expected": "/.../b"},
                    {"id": 104, "description": "Deep valid path navigation", "input": ["/var/log/../log/syslog/../../etc"], "expected": "/etc"},
                    {"id": 105, "description": "Consecutive periods within single component", "input": ["/a/..b"], "expected": "/a/..b"}
                ]
            }
        ]

    elif domain == "Data Science":
        return [
            {
                "id": "code_1",
                "type": "coding",
                "difficulty": "easy",
                "points": 12,
                "topic": "Time-Series & Missing Data Imputation",
                "title": "Sensor Metric Missing Value Imputer",
                "description": (
                    "In time-series sensor ingestion, missing telemetry readings are flagged with `-1`.\n\n"
                    "Given an array of integer readings `readings`:\n"
                    "1. Replace each missing value (`-1`) with the integer average (rounded down) of the immediate valid preceding reading and immediate valid succeeding reading.\n"
                    "2. If a `-1` is at the beginning or end of the array, or if no valid neighbor exists on one side, replace it with the nearest available valid neighbor.\n"
                    "3. If all values in `readings` are `-1`, return the original array unchanged."
                ),
                "constraints": [
                    "1 <= readings.length <= 10^4",
                    "-1 <= readings[i] <= 10^6",
                    "Return a new or updated array with all missing values replaced"
                ],
                "examples": [
                    {"input": "readings = [10, -1, 30]", "output": "[10, 20, 30]", "explanation": "Average of 10 and 30 is (10+30)//2 = 20."},
                    {"input": "readings = [-1, 20, 40]", "output": "[20, 20, 40]", "explanation": "Leading -1 has no predecessor; copies nearest successor 20."},
                    {"input": "readings = [15, 25, -1]", "output": "[15, 25, 25]", "explanation": "Trailing -1 has no successor; copies nearest predecessor 25."}
                ],
                "starter_code": {
                    "javascript": "/**\n * @param {number[]} readings\n * @return {number[]}\n */\nfunction solution(readings) {\n    // Write your code here\n    return [];\n}",
                    "python": "def solution(readings: list[int]) -> list[int]:\n    \"\"\"\n    :type readings: list[int]\n    :rtype: list[int]\n    \"\"\"\n    # Write your code here\n    pass",
                    "java": "import java.util.*;\n\nclass Solution {\n    public int[] solution(int[] readings) {\n        // Write your code here\n        return new int[0];\n    }\n}",
                    "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    vector<int> solution(vector<int>& readings) {\n        // Write your code here\n        return {};\n    }\n};",
                    "c": "int* solution(int* readings, int readingsSize, int* returnSize) {\n    // Write your code here\n    *returnSize = 0;\n    return NULL;\n}"
                },
                "test_cases": [
                    {"id": 1, "description": "Single internal missing value", "input": [[10, -1, 30]], "expected": [10, 20, 30]},
                    {"id": 2, "description": "Leading boundary missing value", "input": [[-1, 20, 40]], "expected": [20, 20, 40]},
                    {"id": 3, "description": "Trailing boundary missing value", "input": [[15, 25, -1]], "expected": [15, 25, 25]}
                ],
                "hidden_test_cases": [
                    {"id": 101, "description": "All values are missing", "input": [[-1, -1, -1]], "expected": [-1, -1, -1]},
                    {"id": 102, "description": "Single element array valid", "input": [[42]], "expected": [42]},
                    {"id": 103, "description": "Odd sum integer division floor", "input": [[10, -1, 25]], "expected": [10, 17, 25]},
                    {"id": 104, "description": "Consecutive missing values", "input": [[10, -1, -1, 40]], "expected": [10, 25, 25, 40]},
                    {"id": 105, "description": "No missing values array unchanged", "input": [[1, 2, 3, 4]], "expected": [1, 2, 3, 4]}
                ]
            },
            {
                "id": "code_2",
                "type": "coding",
                "difficulty": "medium",
                "points": 18,
                "topic": "Cohort Analytics & Group Aggregation",
                "title": "Customer Retention 30-Day Cohort Aggregator",
                "description": (
                    "In business analytics, evaluating user retention within cohorts is a core metric.\n\n"
                    "Given an array of user activity log strings formatted as: `\"user_id signup_day activity_day\"` (where days are integers from 1 to 365):\n"
                    "1. A user is retained if they performed an activity strictly between 1 and 30 days after their signup day (`1 <= activity_day - signup_day <= 30`).\n"
                    "2. Return the unique list of retained user IDs, sorted alphabetically in ascending order.\n"
                    "3. If no users met the retention criteria, return an empty array `[]`."
                ),
                "constraints": [
                    "1 <= logs.length <= 10^4",
                    "user_id is a non-empty alphanumeric string",
                    "1 <= signup_day <= activity_day <= 365",
                    "Output list must contain no duplicates and be sorted alphabetically"
                ],
                "examples": [
                    {"input": "logs = ['u1 10 25', 'u2 1 45', 'u3 5 10']", "output": "['u1', 'u3']", "explanation": "u1 diff 15 (<=30); u2 diff 44 (>30); u3 diff 5 (<=30)."},
                    {"input": "logs = ['alice 1 50', 'bob 100 200']", "output": "[]", "explanation": "All user activities occurred more than 30 days post-signup."}
                ],
                "starter_code": {
                    "javascript": "/**\n * @param {string[]} logs\n * @return {string[]}\n */\nfunction solution(logs) {\n    // Write your code here\n    return [];\n}",
                    "python": "def solution(logs: list[str]) -> list[str]:\n    \"\"\"\n    :type logs: list[str]\n    :rtype: list[str]\n    \"\"\"\n    # Write your code here\n    pass",
                    "java": "import java.util.*;\n\nclass Solution {\n    public String[] solution(String[] logs) {\n        // Write your code here\n        return new String[0];\n    }\n}",
                    "cpp": "#include <vector>\n#include <string>\nusing namespace std;\n\nclass Solution {\npublic:\n    vector<string> solution(vector<string>& logs) {\n        // Write your code here\n        return {};\n    }\n};",
                    "c": "char** solution(char** logs, int logsSize, int* returnSize) {\n    // Write your code here\n    *returnSize = 0;\n    return NULL;\n}"
                },
                "test_cases": [
                    {"id": 1, "description": "Standard retention matching", "input": [["u1 10 25", "u2 1 45", "u3 5 10"]], "expected": ["u1", "u3"]},
                    {"id": 2, "description": "All activities beyond 30 days", "input": [["alice 1 50", "bob 100 200"]], "expected": []},
                    {"id": 3, "description": "Activity on exact 30-day boundary retained", "input": [["charlie 10 40"]], "expected": ["charlie"]}
                ],
                "hidden_test_cases": [
                    {"id": 101, "description": "Exact 30-day boundary retained", "input": [["target 10 40"]], "expected": ["target"]},
                    {"id": 102, "description": "31-day boundary not retained", "input": [["late 10 41"]], "expected": []},
                    {"id": 103, "description": "Activity on same day as signup not retained", "input": [["day_zero 15 15"]], "expected": []},
                    {"id": 104, "description": "Multiple qualifying entries deduplicated", "input": [["vip 5 10", "vip 5 20", "vip 5 25"]], "expected": ["vip"]},
                    {"id": 105, "description": "Alphabetical sorting across multiple cohorts", "input": [["zack 10 20", "adam 1 15", "mary 50 65"]], "expected": ["adam", "mary", "zack"]}
                ]
            }
        ]

    elif domain == "AI / ML":
        return [
            {
                "id": "code_1",
                "type": "coding",
                "difficulty": "easy",
                "points": 12,
                "topic": "Vector Operations & Top-K Retrieval",
                "title": "Vector Dot Product & Top-K Index Selector",
                "description": (
                    "In vector search and semantic retrieval, candidate embeddings are scored against a query.\n\n"
                    "Given a 1D query vector `query` (length $D$), an array of candidate 1D vectors `candidates` (each length $D$), and an integer `k`:\n"
                    "1. Compute the dot product between `query` and each candidate vector: $\\sum_{i=0}^{D-1} query[i] \\times candidate[i]$.\n"
                    "2. Return the 0-based indices of the top $k$ candidates with the highest dot products, sorted in ascending order by index.\n"
                    "3. If $k$ is greater than or equal to `candidates.length`, return all indices `[0, 1, ..., candidates.length - 1]`."
                ),
                "constraints": [
                    "1 <= query.length <= 10^2",
                    "1 <= candidates.length <= 10^3",
                    "1 <= k <= 10^3",
                    "candidates[i].length == query.length"
                ],
                "examples": [
                    {"input": "query = [1, 0], candidates = [[1, 0], [0, 1], [2, 0]], k = 2", "output": "[0, 2]", "explanation": "Dot products: c0=1, c1=0, c2=2. Top 2 are indices 2 and 0; returned sorted by index: [0, 2]."},
                    {"input": "query = [2, 3], candidates = [[1, 1], [-1, -1]], k = 1", "output": "[0]", "explanation": "c0 = 2*1+3*1 = 5, c1 = 2*-1+3*-1 = -5. Top 1 is index [0]."}
                ],
                "starter_code": {
                    "javascript": "/**\n * @param {number[]} query\n * @param {number[][]} candidates\n * @param {number} k\n * @return {number[]}\n */\nfunction solution(query, candidates, k) {\n    // Write your code here\n    return [];\n}",
                    "python": "def solution(query: list[int], candidates: list[list[int]], k: int) -> list[int]:\n    \"\"\"\n    :type query: list[int]\n    :type candidates: list[list[int]]\n    :type k: int\n    :rtype: list[int]\n    \"\"\"\n    # Write your code here\n    pass",
                    "java": "import java.util.*;\n\nclass Solution {\n    public int[] solution(int[] query, int[][] candidates, int k) {\n        // Write your code here\n        return new int[0];\n    }\n}",
                    "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    vector<int> solution(vector<int>& query, vector<vector<int>>& candidates, int k) {\n        // Write your code here\n        return {};\n    }\n};",
                    "c": "int* solution(int* query, int qSize, int** candidates, int cRows, int cCols, int k, int* returnSize) {\n    // Write your code here\n    *returnSize = 0;\n    return NULL;\n}"
                },
                "test_cases": [
                    {"id": 1, "description": "Top-2 selection with 2D vectors", "input": [[1, 0], [[1, 0], [0, 1], [2, 0]], 2], "expected": [0, 2]},
                    {"id": 2, "description": "Single top match positive vs negative", "input": [[2, 3], [[1, 1], [-1, -1]], 1], "expected": [0]},
                    {"id": 3, "description": "k equals candidates length returns all indices sorted", "input": [[1, 1], [[2, 2], [3, 3]], 2], "expected": [0, 1]}
                ],
                "hidden_test_cases": [
                    {"id": 101, "description": "k exceeds candidates count", "input": [[1, 1], [[2, 2], [3, 3]], 5], "expected": [0, 1]},
                    {"id": 102, "description": "Orthogonal zero dot products", "input": [[1, 0, 0], [[0, 1, 0], [0, 0, 1]], 1], "expected": [0]},
                    {"id": 103, "description": "Single element dimension", "input": [[5], [[-2], [10], [4]], 2], "expected": [1, 2]},
                    {"id": 104, "description": "Negative query vector", "input": [[-1, -1], [[1, 1], [-2, -2], [0, 0]], 1], "expected": [1]},
                    {"id": 105, "description": "Exact tie preserve lowest index tiebreaker", "input": [[1, 1], [[2, 2], [2, 2], [1, 1]], 2], "expected": [0, 1]}
                ]
            },
            {
                "id": "code_2",
                "type": "coding",
                "difficulty": "medium",
                "points": 18,
                "topic": "Token Processing & Sliding Chunks",
                "title": "Token Context Window Chunk Splitter",
                "description": (
                    "In LLM inference and dataset preprocessing, long sequences of token IDs must be chunked with overlap.\n\n"
                    "Given an array of integer token IDs `tokens`, a maximum chunk size `chunk_size`, and an overlap count `overlap`:\n"
                    "1. Divide `tokens` into consecutive slices of length `chunk_size`.\n"
                    "2. Each subsequent chunk starts `chunk_size - overlap` positions after the previous chunk's start (step size).\n"
                    "3. If the final slice extends past the end of `tokens`, take the remaining tokens as the final chunk.\n"
                    "4. If `tokens` is empty, return an empty array `[]`."
                ),
                "constraints": [
                    "0 <= tokens.length <= 10^4",
                    "1 <= chunk_size <= 10^3",
                    "0 <= overlap < chunk_size",
                    "tokens[i] are non-negative token IDs"
                ],
                "examples": [
                    {"input": "tokens = [1, 2, 3, 4, 5], chunk_size = 3, overlap = 1", "output": "[[1, 2, 3], [3, 4, 5]]", "explanation": "Step is 3 - 1 = 2. Chunk 1: [1, 2, 3] (idx 0..2). Chunk 2: [3, 4, 5] (idx 2..4)."},
                    {"input": "tokens = [10, 20], chunk_size = 3, overlap = 1", "output": "[[10, 20]]", "explanation": "Length 2 < chunk_size 3; single chunk returned."}
                ],
                "starter_code": {
                    "javascript": "/**\n * @param {number[]} tokens\n * @param {number} chunk_size\n * @param {number} overlap\n * @return {number[][]}\n */\nfunction solution(tokens, chunk_size, overlap) {\n    // Write your code here\n    return [];\n}",
                    "python": "def solution(tokens: list[int], chunk_size: int, overlap: int) -> list[list[int]]:\n    \"\"\"\n    :type tokens: list[int]\n    :type chunk_size: int\n    :type overlap: int\n    :rtype: list[list[int]]\n    \"\"\"\n    # Write your code here\n    pass",
                    "java": "import java.util.*;\n\nclass Solution {\n    public int[][] solution(int[] tokens, int chunk_size, int overlap) {\n        // Write your code here\n        return new int[0][0];\n    }\n}",
                    "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    vector<vector<int>> solution(vector<int>& tokens, int chunk_size, int overlap) {\n        // Write your code here\n        return {};\n    }\n};",
                    "c": "int** solution(int* tokens, int tokensSize, int chunk_size, int overlap, int* returnSize, int** returnColumnSizes) {\n    // Write your code here\n    *returnSize = 0;\n    return NULL;\n}"
                },
                "test_cases": [
                    {"id": 1, "description": "Standard 5-token chunking with 1-token overlap", "input": [[1, 2, 3, 4, 5], 3, 1], "expected": [[1, 2, 3], [3, 4, 5]]},
                    {"id": 2, "description": "Tokens shorter than chunk size", "input": [[10, 20], 3, 1], "expected": [[10, 20]]},
                    {"id": 3, "description": "Adjacent chunks with zero overlap", "input": [[1, 2, 3, 4], 2, 0], "expected": [[1, 2], [3, 4]]}
                ],
                "hidden_test_cases": [
                    {"id": 101, "description": "Empty tokens array boundary", "input": [[], 4, 2], "expected": []},
                    {"id": 102, "description": "Zero overlap strictly adjacent chunks", "input": [[1, 2, 3, 4], 2, 0], "expected": [[1, 2], [3, 4]]},
                    {"id": 103, "description": "Single element chunk size", "input": [[100, 200, 300], 1, 0], "expected": [[100], [200], [300]]},
                    {"id": 104, "description": "Partial trailing chunk", "input": [[1, 2, 3, 4, 5, 6, 7], 4, 2], "expected": [[1, 2, 3, 4], [3, 4, 5, 6], [5, 6, 7]]},
                    {"id": 105, "description": "Tokens exactly equal to chunk size", "input": [[5, 6, 7], 3, 1], "expected": [[5, 6, 7]]}
                ]
            }
        ]

    else:
        # Default Full Stack / SWE
        return [
            {
                "id": "code_1",
                "type": "coding",
                "difficulty": "easy",
                "points": 12,
                "topic": "Algorithms & Array Processing",
                "title": "Two-Sum Target Pair Finder",
                "description": (
                    "Given an array of integers `nums` and an integer `target`, return indices of the two numbers such that they add up to `target`.\n"
                    "Assume exactly one solution exists and do not use the same element twice. Return sorted indices `[i, j]`."
                ),
                "constraints": [
                    "2 <= nums.length <= 10^4",
                    "-10^9 <= nums[i] <= 10^9",
                    "-10^9 <= target <= 10^9",
                    "Exactly one valid answer exists; you may not use the same element twice",
                    "Return the indices sorted in ascending order [i, j]"
                ],
                "examples": [
                    {"input": "nums = [2, 7, 11, 15], target = 9", "output": "[0, 1]", "explanation": "nums[0] + nums[1] == 2 + 7 == 9. Return [0, 1]."},
                    {"input": "nums = [3, 2, 4], target = 6", "output": "[1, 2]", "explanation": "nums[1] + nums[2] == 2 + 4 == 6. Return [1, 2]."},
                    {"input": "nums = [3, 3], target = 6", "output": "[0, 1]", "explanation": "nums[0] + nums[1] == 3 + 3 == 6. Return [0, 1]."}
                ],
                "starter_code": {
                    "javascript": "/**\n * @param {number[]} nums\n * @param {number} target\n * @return {number[]}\n */\nfunction solution(nums, target) {\n    // Write your code here\n    return [];\n}",
                    "python": "def solution(nums: list[int], target: int) -> list[int]:\n    \"\"\"\n    :type nums: list[int]\n    :type target: int\n    :rtype: list[int]\n    \"\"\"\n    # Write your code here\n    pass",
                    "java": "import java.util.*;\n\nclass Solution {\n    public int[] solution(int[] nums, int target) {\n        // Write your code here\n        return new int[]{};\n    }\n}",
                    "cpp": "#include <vector>\nusing namespace std;\n\nclass Solution {\npublic:\n    vector<int> solution(vector<int>& nums, int target) {\n        // Write your code here\n        return {};\n    }\n};",
                    "c": "#include <stdio.h>\n#include <stdlib.h>\n\nint* solution(int* nums, int numsSize, int target, int* returnSize) {\n    // Write your code here\n    *returnSize = 0;\n    return NULL;\n}"
                },
                "test_cases": [
                    {"id": 1, "description": "Standard positive target", "input": [[2, 7, 11, 15], 9], "expected": [0, 1]},
                    {"id": 2, "description": "Middle indices solution", "input": [[3, 2, 4], 6], "expected": [1, 2]},
                    {"id": 3, "description": "Duplicate values", "input": [[3, 3], 6], "expected": [0, 1]}
                ],
                "hidden_test_cases": [
                    {"id": 101, "description": "Zero and negative elements", "input": [[-3, 4, 3, 90], 0], "expected": [0, 2]},
                    {"id": 102, "description": "Target with large 7-digit values", "input": [[1000000, 500, 1000000], 2000000], "expected": [0, 2]},
                    {"id": 103, "description": "Negative numbers target", "input": [[-1, -2, -3, -4, -5], -8], "expected": [2, 4]},
                    {"id": 104, "description": "Adjacent elements at end of array", "input": [[1, 5, 10, 20, 25, 30], 55], "expected": [4, 5]},
                    {"id": 105, "description": "Both zeros in array", "input": [[0, 4, 3, 0], 0], "expected": [0, 3]}
                ]
            },
            {
                "id": "code_2",
                "type": "coding",
                "difficulty": "medium",
                "points": 18,
                "topic": "String Manipulation & Stack",
                "title": "Valid Bracket Sequence Validator",
                "description": (
                    "Given a string `s` containing just the characters `'('`, `')'`, `'{'`, `'}'`, `'['` and `']'`, determine if the input string is valid.\n"
                    "Open brackets must be closed by the same type of brackets in the correct order."
                ),
                "constraints": [
                    "1 <= s.length <= 10^4",
                    "s consists of parentheses and brackets only: '()[]{}'.",
                    "Open brackets must be closed by the same type of brackets in correct nesting order.",
                    "An empty string is considered valid."
                ],
                "examples": [
                    {"input": "s = '()[]{}'", "output": "true", "explanation": "All three bracket pairs open and close symmetrically."},
                    {"input": "s = '(]'", "output": "false", "explanation": "Opening round bracket is incorrectly closed with a square bracket."},
                    {"input": "s = '{[()()]}'", "output": "true", "explanation": "Deeply nested brackets match properly from innermost to outermost."}
                ],
                "starter_code": {
                    "javascript": "/**\n * @param {string} s\n * @return {boolean}\n */\nfunction solution(s) {\n    // Write your code here\n    return false;\n}",
                    "python": "def solution(s: str) -> bool:\n    \"\"\"\n    :type s: str\n    :rtype: bool\n    \"\"\"\n    # Write your code here\n    pass",
                    "java": "import java.util.*;\n\nclass Solution {\n    public boolean solution(String s) {\n        // Write your code here\n        return false;\n    }\n}",
                    "cpp": "#include <string>\nusing namespace std;\n\nclass Solution {\npublic:\n    bool solution(string s) {\n        // Write your code here\n        return false;\n    }\n};",
                    "c": "#include <stdbool.h>\n\nbool solution(char* s) {\n    // Write your code here\n    return false;\n}"
                },
                "test_cases": [
                    {"id": 1, "description": "Standard nested pairs", "input": ["()[]{}"], "expected": True},
                    {"id": 2, "description": "Mismatched bracket types", "input": ["(]"], "expected": False},
                    {"id": 3, "description": "Single closing bracket", "input": ["]"], "expected": False}
                ],
                "hidden_test_cases": [
                    {"id": 101, "description": "All opening brackets without closing", "input": ["((((("], "expected": False},
                    {"id": 102, "description": "Empty string boundary", "input": [""], "expected": True},
                    {"id": 103, "description": "Complex deeply nested bracket sequence", "input": ["{[()()]}"], "expected": True},
                    {"id": 104, "description": "Odd length sequence", "input": ["()("], "expected": False},
                    {"id": 105, "description": "Closing bracket first", "input": [")()("], "expected": False}
                ]
            }
        ]


def _get_fallback_questions(role_slug: str | None, role_title: str | None, candidate_seed: str = "") -> tuple[list[dict], list[dict]]:
    """Returns 18 calibrated MCQs (15 Domain + 3 Core CS) and 2 Applied Domain DSA coding problems.

    The bank is honestly labelled: 10 Easy @ 3 pts and 8 Medium @ 5 pts, with
    no Hard items. Medium questions are never relabelled as Hard; a package
    that needs the three hard slots must obtain them from the gated LLM path.
    """
    title = str(role_title or role_slug or "").lower()

    if "cyber" in title or "security" in title:
        domain = "Cybersecurity"
    elif "data" in title or "analytics" in title:
        domain = "Data Science"
    elif "ai" in title or "ml" in title or "machine learning" in title:
        domain = "AI / ML"
    elif "cloud" in title or "devops" in title or "infra" in title:
        domain = "Cloud & DevOps"
    else:
        domain = "Full Stack Development"

    if domain == "Cloud & DevOps":
        easy_mcqs = [
            {"id": "e_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Git & Version Control",
             "question": "Which Git command creates and immediately switches to a new local branch named 'feature-deploy'?",
             "options": ["git checkout -b feature-deploy", "git branch -m feature-deploy", "git switch --delete feature-deploy", "git merge feature-deploy"],
             "correct_index": 0, "explanation": "'git checkout -b <branch>' or 'git switch -c <branch>' creates and switches to a new branch."},
            {"id": "e_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Linux OS & Processes",
             "question": "In a Linux server terminal, which command displays all actively running processes along with PID and memory consumption?",
             "options": ["ps aux", "cat /etc/hosts", "chmod +x", "ping localhost"],
             "correct_index": 0, "explanation": "'ps aux' or 'top' lists all system processes, resource utilization, and process IDs."},
            {"id": "e_3", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Docker Containers",
             "question": "Which Docker CLI command displays only currently running containers on the host?",
             "options": ["docker ps", "docker images", "docker volume ls", "docker build ."],
             "correct_index": 0, "explanation": "'docker ps' lists running containers; 'docker ps -a' includes stopped containers."},
            {"id": "e_4", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "HTTP Status & Networking",
             "question": "What does an HTTP 504 Gateway Timeout error typically indicate to a site reliability engineer?",
             "options": ["The client sent invalid authentication headers", "The requested page was deleted from disk", "An upstream backend server did not respond to the gateway/proxy within the configured timeout window", "The client browser ran out of local memory"],
             "correct_index": 2, "explanation": "HTTP 504 signifies that an edge gateway/reverse proxy did not receive a timely response from an upstream server."},
            {"id": "e_5", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Kubernetes Architecture",
             "question": "What is the smallest deployable computing unit that can be created and managed in Kubernetes?",
             "options": ["Pod", "Container", "Deployment", "Service"],
             "correct_index": 0, "explanation": "In Kubernetes, a Pod is the smallest execution unit, encapsulating one or more tightly coupled containers sharing network and storage."},
            {"id": "e_6", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Docker Optimization",
             "question": "Why is 'COPY package.json .' placed before 'COPY . .' in efficient Dockerfiles?",
             "options": ["To prevent JavaScript from compiling", "To leverage Docker layer caching and avoid re-installing dependencies when only application source code changes", "To delete the node_modules folder", "To encrypt package dependencies"],
             "correct_index": 1, "explanation": "Docker caches unchanged layers; copying dependency manifests first avoids running costly package installs on code-only edits."},
            {"id": "e_7", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Terraform Infrastructure as Code",
             "question": "Which command must be executed first in a new directory to download required provider plugins before running any Terraform workflow?",
             "options": ["terraform init", "terraform plan", "terraform apply", "terraform refresh"],
             "correct_index": 0, "explanation": "'terraform init' initializes the working directory, downloads provider plugins, and sets up backend state storage."},
            {"id": "e_8", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "CI/CD Automation",
             "question": "In CI/CD automation pipelines (like GitHub Actions), what is the function of an 'on: push' workflow trigger?",
             "options": ["It deletes the repository on every push", "It executes automated pipeline jobs whenever new commits are pushed to specified repository branches", "It converts code into HTML", "It pauses all cloud instances"],
             "correct_index": 1, "explanation": "'on: push' triggers workflow execution upon git commit pushes."},
            # 2 Core CS Easy
            {"id": "cs_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: OS Architecture",
             "question": "In operating system theory, what is a fundamental difference between a Process and a Thread?",
             "options": ["Processes have independent virtual address spaces, while threads within a process share the same memory space", "Threads run in user space while processes run only in firmware", "Processes cannot execute code", "Threads cannot access CPU registers"],
             "correct_index": 0, "explanation": "Processes are isolated with private memory pages; threads share memory and file descriptors within the parent process."},
            {"id": "cs_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Computer Networks",
             "question": "Why is TCP preferred over UDP for configuration management and HTTP web traffic?",
             "options": ["TCP guarantees reliable, ordered packet delivery with error detection and retransmission", "TCP operates without network packets", "UDP is proprietary to single vendors", "TCP packets travel faster than light"],
             "correct_index": 0, "explanation": "TCP provides reliable, sequenced byte-stream delivery via handshakes and acknowledgments, critical for configuration and web traffic."}
        ]
        medium_mcqs = [
            {"id": "m_1", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Kubernetes Troubleshooting",
             "question": "When a Kubernetes Pod enters a 'CrashLoopBackOff' state, which diagnostic step is most effective first?",
             "options": ["Restart the entire physical datacenter", "Run 'kubectl logs <pod-name>' and 'kubectl describe pod <pod-name>' to inspect termination exit codes and events", "Delete the Kubernetes cluster", "Increase network MTU size"],
             "correct_index": 1, "explanation": "'kubectl logs' inspects application crashes and 'kubectl describe' surfaces OOMKilled or configuration failure events."},
            {"id": "m_2", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Container Networking",
             "question": "In Docker container networking, how does 'bridge' mode differ from 'host' mode?",
             "options": ["Bridge mode assigns an isolated private IP address to the container behind NAT, whereas host mode binds directly to the host machine's network stack", "Bridge mode only works on macOS", "Host mode disables all container ports", "Bridge mode prevents internet access permanently"],
             "correct_index": 0, "explanation": "Bridge network provides internal namespace isolation with port mapping; host mode shares the host's network namespace directly."},
            {"id": "m_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Reverse Proxies",
             "question": "In Nginx reverse proxy configuration, what is the role of the 'proxy_pass' directive?",
             "options": ["To compile static C++ files", "To forward incoming client HTTP requests to a designated upstream backend service", "To generate SSL certificates dynamically", "To terminate network sockets abruptly"],
             "correct_index": 1, "explanation": "'proxy_pass' proxies client traffic to upstream backend applications or servers."},
            {"id": "m_4", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Kubernetes Scaling",
             "question": "What metric source does the Kubernetes Horizontal Pod Autoscaler (HPA) primarily monitor to scale deployment replicas?",
             "options": ["Observed CPU/memory metrics or custom metrics from the Metrics Server", "The size of source code repositories", "The number of lines of YAML", "Database disk sector counts"],
             "correct_index": 0, "explanation": "HPA queries metrics APIs to scale pod replica counts based on observed resource utilization thresholds."},
            {"id": "m_5", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Infrastructure as Code",
             "question": "Why is remote state locking (e.g. AWS DynamoDB with S3) recommended for team Terraform workflows?",
             "options": ["It compresses Terraform files into ZIP archives", "It prevents concurrent execution of 'terraform apply', preventing state corruption and race conditions", "It automatically writes Terraform code", "It removes the need for cloud credentials"],
             "correct_index": 1, "explanation": "State locking ensures only one engineer or pipeline can mutate infrastructure state at a time, avoiding corruption."},
            {"id": "m_6", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Cloud Security & Secrets",
             "question": "Why is injecting API keys via environment variables or secret managers preferred over hardcoding them into Docker images?",
             "options": ["Hardcoded image secrets are baked into image layers and visible to anyone with read access to the image registry", "Docker cannot run images with secrets", "Environment variables increase CPU clock speed", "Secret managers double network speed"],
             "correct_index": 0, "explanation": "Image layers are inspectable; external secret injection keeps credentials out of version control and image registries."},
            {"id": "m_7", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Monitoring & Metrics",
             "question": "How does Prometheus collect application operational metrics from microservices?",
             "options": ["By polling and scraping HTTP metrics endpoints (e.g. '/metrics') exposed by monitored targets", "By reading candidate hard drives directly", "By intercepting all physical Ethernet packets", "By emailing developers daily logs"],
             "correct_index": 0, "explanation": "Prometheus uses a pull model, periodically scraping metrics formatted endpoints exposed by monitored instances."},
            # 1 Core CS Medium
            {"id": "cs_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Core CS: Networking & DNS",
             "question": "In DNS architecture, what is the key difference between an A Record and a CNAME Record?",
             "options": ["An A Record maps a hostname directly to an IPv4 address; a CNAME maps an alias hostname to another canonical domain name", "A Records are for email only; CNAME is for databases", "CNAME cannot resolve internet traffic", "A Records only support IPv6"],
             "correct_index": 0, "explanation": "A Records map hostname -> IP; CNAME records create an alias hostname -> canonical hostname."}
        ]

    elif domain == "Data Science":
        easy_mcqs = [
            {"id": "e_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "SQL Aggregations",
             "question": "In SQL, which clause is used to group table rows sharing the same column values for aggregate calculations?",
             "options": ["GROUP BY", "ORDER BY", "JOIN ON", "LIMIT"],
             "correct_index": 0, "explanation": "GROUP BY partitions rows into summary groups for aggregates like COUNT, SUM, and AVG."},
            {"id": "e_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Pandas Data Cleaning",
             "question": "In Pandas, which method is used to replace NaN / missing values with a designated constant or column mean?",
             "options": ["df.fillna()", "df.dropna()", "df.pop()", "df.groupby()"],
             "correct_index": 0, "explanation": "fillna() imputes missing values; dropna() deletes rows/columns containing missing values."},
            {"id": "e_3", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Descriptive Statistics",
             "question": "Why is the Median often preferred over the Mean when analyzing skewed salary or income data?",
             "options": ["The Median is robust and not skewed by extreme outliers", "The Mean cannot be calculated for numbers", "The Median requires less disk space", "The Mean is always equal to zero"],
             "correct_index": 0, "explanation": "Median represents the 50th percentile and remains stable in the presence of extreme outliers."},
            {"id": "e_4", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Database Relationships",
             "question": "What is the primary role of a Foreign Key in relational database modeling?",
             "options": ["To enforce referential integrity between records in two related tables", "To encrypt user passwords", "To sort query outputs automatically", "To compress tabular files"],
             "correct_index": 0, "explanation": "Foreign keys ensure values in child tables correspond to valid primary keys in parent tables."},
            {"id": "e_5", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "SQL Filtering",
             "question": "What is the critical distinction between WHERE and HAVING in SQL queries?",
             "options": ["WHERE filters individual rows before aggregation; HAVING filters aggregated groups after GROUP BY", "WHERE only works on strings; HAVING works on integers", "HAVING is for joins only", "WHERE cannot be used in SELECT queries"],
             "correct_index": 0, "explanation": "WHERE filters raw rows prior to aggregation; HAVING filters the post-aggregation groups."},
            {"id": "e_6", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Pandas Indexing",
             "question": "In Pandas, how does 'df.iloc' differ fundamentally from 'df.loc'?",
             "options": ["'df.iloc' accesses data strictly by integer index positions, whereas 'df.loc' accesses data by labels/names", "'df.iloc' only reads strings", "'df.loc' deletes selected rows", "'df.iloc' modifies data permanently on disk"],
             "correct_index": 0, "explanation": "iloc is integer-location based (0 to length-1); loc is label/name based."},
            {"id": "e_7", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Data Visualization",
             "question": "Which chart type is most appropriate for visualizing the frequency distribution of a continuous numerical variable?",
             "options": ["Histogram", "Pie Chart", "Treemap", "Radar Chart"],
             "correct_index": 0, "explanation": "Histograms bin continuous values into intervals to display empirical probability distributions."},
            {"id": "e_8", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Feature Engineering",
             "question": "What is the primary objective of Min-Max feature normalization?",
             "options": ["To scale numerical features into a standard bounded range (typically 0 to 1)", "To convert numbers into categorical strings", "To delete rows with missing data", "To double the variance of the dataset"],
             "correct_index": 0, "explanation": "Min-Max normalization rescales features to [0, 1], preventing large-magnitude features from dominating distance metrics."},
            # 2 Core CS Easy
            {"id": "cs_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Algorithmic Complexity",
             "question": "What is the worst-case time complexity of binary search on a sorted array of N elements?",
             "options": ["O(log N)", "O(1)", "O(N)", "O(N^2)"],
             "correct_index": 0, "explanation": "Binary search halves the search space with each comparison, running in O(log N) time."},
            {"id": "cs_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Memory Locality",
             "question": "Why do contiguous array data structures generally offer faster sequential scanning than linked pointer nodes?",
             "options": ["Because contiguous memory addresses exploit CPU hardware cache line prefetching (spatial locality)", "Because linked lists cannot store numbers", "Because arrays do not require RAM", "Because pointer dereferencing uses zero CPU cycles"],
             "correct_index": 0, "explanation": "Spatial locality allows CPU caches to load whole memory blocks, accelerating contiguous array traversals."}
        ]
        medium_mcqs = [
            {"id": "m_1", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "SQL Window Functions",
             "question": "In SQL analytical window queries, what is the difference between RANK() and DENSE_RANK() when ties occur?",
             "options": ["RANK() skips subsequent rank numbers after ties (e.g. 1, 2, 2, 4); DENSE_RANK() assigns consecutive rank numbers (e.g. 1, 2, 2, 3)", "RANK() only works with dates", "DENSE_RANK() deletes tie rows", "RANK() assigns negative integers to ties"],
             "correct_index": 0, "explanation": "RANK produces rank gaps after duplicate ties; DENSE_RANK maintains dense consecutive ordering."},
            {"id": "m_2", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Data Preprocessing",
             "question": "When training predictive models on severely imbalanced fraud data (99% non-fraud, 1% fraud), why is Accuracy misleading?",
             "options": ["Because a trivial model that always predicts 'non-fraud' achieves 99% accuracy while detecting zero actual fraud cases", "Because accuracy cannot be represented as a percentage", "Because accuracy is only for regression models", "Because imbalanced datasets cause math division errors"],
             "correct_index": 0, "explanation": "High baseline class prevalence creates deceptive accuracy figures; Precision, Recall, and PR-AUC are required."},
            {"id": "m_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Evaluation & Validation",
             "question": "How does data leakage occur during feature scaling or imputation?",
             "options": ["Fitting an imputer or scaler on the entire dataset (including test set) before performing the train/test split", "Writing code in Python instead of SQL", "Saving files as CSV instead of JSON", "Splitting data 80/20 randomly"],
             "correct_index": 0, "explanation": "Fitting scalers on test data leaks test distribution statistics into model training, leading to over-optimistic performance."},
            {"id": "m_4", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Model Generalization",
             "question": "What is the primary advantage of K-Fold Cross-Validation over a single static train/test split?",
             "options": ["It evaluates model performance across multiple distinct validation folds, reducing variance in performance estimates", "It guarantees 100% training accuracy", "It reduces dataset size by K times", "It eliminates the need for test data completely"],
             "correct_index": 0, "explanation": "K-fold cross-validation averages validation metrics across K iterations, yielding robust generalization estimates."},
            {"id": "m_5", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Pandas Relational Operations",
             "question": "In Pandas, what does 'df1.merge(df2, on=\"id\", how=\"inner\")' produce?",
             "options": ["A DataFrame containing only rows whose 'id' key exists in BOTH df1 and df2", "A DataFrame containing all rows from df1 and none from df2", "A vertical concatenation of both tables", "A summary statistics table"],
             "correct_index": 0, "explanation": "Inner merge retains only records with matching join keys across both DataFrames."},
            {"id": "m_6", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Overfitting Diagnosis",
             "question": "During model iteration, if training error continues decreasing while validation error begins steadily climbing, what is happening?",
             "options": ["The model is overfitting to training noise and losing generalization ability", "The model is underfitting", "The training dataset is too large", "The learning rate is zero"],
             "correct_index": 0, "explanation": "Diverging training and validation loss curves are the classic signature of model overfitting."},
            {"id": "m_7", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Classification Metrics",
             "question": "In medical disease detection where missing a positive patient has grave consequences, which metric should be prioritized?",
             "options": ["Recall (Sensitivity) to minimize False Negatives", "Precision to maximize False Negatives", "Specificity to ignore positive cases", "Accuracy alone"],
             "correct_index": 0, "explanation": "High recall minimizes false negatives, ensuring individuals with the condition are identified."},
            # 1 Core CS Medium
            {"id": "cs_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Core CS: Columnar Storage",
             "question": "Why is columnar storage (e.g. Apache Parquet) vastly faster than row storage (e.g. CSV) for analytical aggregate queries?",
             "options": ["Analytical queries typically project only a few columns; columnar formats only read the required column blocks from disk, minimizing I/O", "Columnar formats delete unused data permanently", "CSV files cannot be compressed", "Parquet files run on GPUs only"],
             "correct_index": 0, "explanation": "Columnar formats enable column pruning and vector compression, drastically reducing disk read bandwidth for analytics."}
        ]

    elif domain == "AI / ML":
        easy_mcqs = [
            {"id": "e_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "ML Fundamentals",
             "question": "What is the core difference between Supervised Learning and Unsupervised Learning?",
             "options": ["Supervised learning trains on labeled input-output pairs; Unsupervised learning discovers hidden patterns in unlabeled data", "Supervised learning runs without algorithms", "Unsupervised learning requires humans to label every data point", "Supervised learning cannot predict numbers"],
             "correct_index": 0, "explanation": "Supervised learning uses ground-truth labels; unsupervised learning clusters or reduces dimensionality without labels."},
            {"id": "e_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Overfitting Concepts",
             "question": "Which empirical symptom most clearly indicates an overfitted Machine Learning model?",
             "options": ["Very low training error combined with significantly higher validation error", "High error on both training and validation sets", "Zero parameters in the neural network", "Model predictions that never change"],
             "correct_index": 0, "explanation": "Overfitting occurs when a model memorizes training noise, degrading validation performance."},
            {"id": "e_3", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Neural Network Activations",
             "question": "What is the mathematical definition of the standard ReLU (Rectified Linear Unit) activation function?",
             "options": ["f(x) = max(0, x)", "f(x) = 1 / (1 + e^-x)", "f(x) = x^2", "f(x) = tanh(x)"],
             "correct_index": 0, "explanation": "ReLU returns x for positive inputs and 0 for negative inputs, offering fast computation and mitigating vanishing gradients."},
            {"id": "e_4", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Embeddings & Representations",
             "question": "In modern Natural Language Processing, what is an Embedding?",
             "options": ["A dense numerical vector that maps words or tokens into a continuous semantic coordinate space", "A dictionary of spelling corrections", "An encrypted database password", "A physical microchip"],
             "correct_index": 0, "explanation": "Embeddings represent tokens or entities as dense continuous vectors where geometric proximity reflects semantic similarity."},
            {"id": "e_5", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Training Terminology",
             "question": "In deep learning model training, what is the definition of one 'Epoch'?",
             "options": ["One complete forward and backward pass of the entire training dataset through the model", "The time it takes to save a file", "Processing a single training sample", "A single GPU clock cycle"],
             "correct_index": 0, "explanation": "An epoch represents one full iteration through all training samples in the dataset."},
            {"id": "e_6", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Optimization Basics",
             "question": "What is the function of the 'Learning Rate' hyperparameter in Gradient Descent?",
             "options": ["It scales the step size taken in the direction of the negative gradient during parameter updates", "It determines the number of layers in a neural network", "It controls internet download speed", "It sets the dataset train/test ratio"],
             "correct_index": 0, "explanation": "The learning rate scales parameter gradient updates; too large causes divergence, too small causes slow convergence."},
            {"id": "e_7", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Classification Outputs",
             "question": "Which activation function is standard in the output layer of a binary classification neural network?",
             "options": ["Sigmoid", "Softmax with 10 classes", "Linear Identity", "Step function"],
             "correct_index": 0, "explanation": "Sigmoid squashes real-valued outputs into a [0, 1] probability range for binary decisions."},
            {"id": "e_8", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Data Encoding",
             "question": "What does One-Hot Encoding do to a categorical feature with N distinct classes?",
             "options": ["Creates N binary indicator columns where exactly one column is 1 and the rest are 0", "Replaces categories with random floats", "Deletes categories with few occurrences", "Converts all categories into a single integer"],
             "correct_index": 0, "explanation": "One-hot encoding represents discrete categories as orthogonal binary vectors."},
            # 2 Core CS Easy
            {"id": "cs_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Matrix Algebra",
             "question": "If matrix A has dimensions (M x K) and matrix B has dimensions (K x N), what are the dimensions of matrix product C = A * B?",
             "options": ["(M x N)", "(K x K)", "(M x M)", "(N x M)"],
             "correct_index": 0, "explanation": "Matrix multiplication contracts the inner dimension K, yielding an (M x N) result matrix."},
            {"id": "cs_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Hardware Architecture",
             "question": "Why are GPUs fundamentally faster than CPUs for training deep neural networks?",
             "options": ["GPUs have thousands of parallel SIMD arithmetic cores tailored for high-throughput matrix multiplications", "GPUs have faster clock speeds than any CPU", "GPUs do not require electrical power", "CPUs cannot perform floating point math"],
             "correct_index": 0, "explanation": "GPUs feature massive parallel core concurrency optimized for SIMD tensor and matrix arithmetic."}
        ]
        medium_mcqs = [
            {"id": "m_1", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Loss Functions",
             "question": "Why is Binary Cross-Entropy loss preferred over Mean Squared Error (MSE) for binary classification?",
             "options": ["Cross-Entropy penalizes confident incorrect probability predictions much more severely and avoids gradient saturation", "MSE cannot be calculated for fractions", "Cross-Entropy is only for text data", "MSE requires matrix inversion"],
             "correct_index": 0, "explanation": "Cross-entropy loss steepens gradients when probabilities are wrong, speeding up gradient descent compared to MSE."},
            {"id": "m_2", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Regularization Techniques",
             "question": "How does Dropout regularization reduce overfitting during neural network training?",
             "options": ["It randomly deactivates a fraction of neurons on each training step, preventing co-adaptation of features", "It permanently deletes network weights", "It stops training after 10 epochs", "It rounds all weights to zero"],
             "correct_index": 0, "explanation": "Dropout prevents units from co-adapting by randomly zeroing activations during forward passes."},
            {"id": "m_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Evaluation Metrics",
             "question": "What is the harmonic mean of Precision and Recall known as in classification benchmarks?",
             "options": ["F1-Score", "ROC-AUC", "Mean Average Precision (mAP)", "Cohen's Kappa"],
             "correct_index": 0, "explanation": "F1-Score is 2 * (Precision * Recall) / (Precision + Recall), balancing precision and recall."},
            {"id": "m_4", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Training Dynamics",
             "question": "What is the primary benefit of a 'Learning Rate Warmup' schedule in transformer training?",
             "options": ["It prevents unstable gradient updates during early iterations when model weights are random", "It speeds up file saving", "It eliminates the need for backpropagation", "It guarantees zero training loss"],
             "correct_index": 0, "explanation": "Warmup gradually ramps up learning rate from 0, preventing divergence when initial parameters and momentum are uncalibrated."},
            {"id": "m_5", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Confusion Matrix Analysis",
             "question": "In a spam classifier, what does a False Positive represent?",
             "options": ["An important legitimate email was incorrectly classified as spam", "A spam email was classified as spam", "A spam email slipped into the primary inbox", "An email failed to send"],
             "correct_index": 0, "explanation": "False positive: Ground truth negative (legitimate) is erroneously predicted as positive (spam)."},
            {"id": "m_6", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Tokenization Mechanics",
             "question": "Why do modern LLMs use subword tokenization (like BPE) rather than whole-word tokenization?",
             "options": ["Subword tokenization handles rare and unseen compound words by decomposing them, keeping vocabulary size bounded", "Whole-word tokenization runs faster on GPUs", "Subwords eliminate punctuation marks", "BPE encrypts text before training"],
             "correct_index": 0, "explanation": "Subword tokenizers split rare words into known subword pieces, eliminating out-of-vocabulary (OOV) tokens."},
            {"id": "m_7", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "LLM Sampling",
             "question": "During LLM text generation, how does increasing the 'Temperature' hyperparameter affect token generation?",
             "options": ["It flattens the softmax probability distribution, increasing token variety and randomness", "It increases model GPU temperature physically", "It forces the model to pick only the single top token", "It stops generation immediately"],
             "correct_index": 0, "explanation": "Dividing logits by a higher temperature flattens output probabilities, allowing less probable tokens to be sampled."},
            # 1 Core CS Medium
            {"id": "cs_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Core CS: Sparse Data Structures",
             "question": "In large-scale graph neural networks and bag-of-words pipelines, why is Compressed Sparse Row (CSR) format used?",
             "options": ["It stores only non-zero values and their index pointers, reducing memory from O(N^2) to O(non-zeros)", "It converts floats to strings", "It compresses files into GZIP archives", "It only supports binary values"],
             "correct_index": 0, "explanation": "CSR stores indices and non-zero entries, preventing massive memory allocation for sparse matrices."}
        ]

    elif domain == "Cybersecurity":
        easy_mcqs = [
            {"id": "e_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Authentication Security",
             "question": "What defines Multi-Factor Authentication (MFA)?",
             "options": ["Requiring two or more distinct authentication factors (something you know, have, or are)", "Entering the same password twice", "Using passwords longer than 8 characters", "Logging in from two different browsers"],
             "correct_index": 0, "explanation": "MFA combines distinct categories: knowledge (password), possession (phone/token), or inherence (biometrics)."},
            {"id": "e_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Social Engineering",
             "question": "What is the primary characteristic of a Phishing attack?",
             "options": ["Deceptive communications designed to trick users into divulging credentials or sensitive information", "Overheating a server processor", "Physical theft of office laptops", "Injecting raw SQL into database drivers"],
             "correct_index": 0, "explanation": "Phishing impersonates legitimate entities to manipulate victims into revealing confidential data."},
            {"id": "e_3", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Transport Encryption",
             "question": "What primary security protection does HTTPS / TLS provide over plain HTTP?",
             "options": ["Cryptographic encryption, data integrity, and server authenticity in transit", "Guaranteed immunity to SQL injection", "Automatic antivirus scanning", "Free server hosting"],
             "correct_index": 0, "explanation": "TLS encrypts communications, preventing man-in-the-middle eavesdropping and tampering."},
            {"id": "e_4", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Access Control Principles",
             "question": "What does the Principle of Least Privilege mandate in access control?",
             "options": ["Users and service accounts are granted only the minimum permissions necessary to perform their roles", "Every employee receives Administrator access", "Passwords must expire daily", "All web pages must be public"],
             "correct_index": 0, "explanation": "Least privilege limits potential attack vectors by strictly bounding permission scopes."},
            {"id": "e_5", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Input Security",
             "question": "Why is validating and sanitizing user inputs essential in web application security?",
             "options": ["To prevent attackers from injecting malicious scripts or SQL statements into interpreters", "To speed up website animation rendering", "To reduce HTML file size", "To format phone numbers"],
             "correct_index": 0, "explanation": "Unsanitized user inputs allow injection attacks (XSS, SQLi, command injection) when passed to execution environments."},
            {"id": "e_6", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Standard Ports",
             "question": "Which standard network port is designated for encrypted HTTPS web communications?",
             "options": ["443", "80", "22", "21"],
             "correct_index": 0, "explanation": "Port 443 is standard for HTTPS; Port 80 for HTTP; Port 22 for SSH."},
            {"id": "e_7", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Network Defenses",
             "question": "What is the core operational role of a Network Firewall?",
             "options": ["Filtering incoming and outgoing network traffic based on predefined security rules and IP/port policies", "Encrypting database tables on disk", "Generating user passwords", "Speeding up CPU clocks"],
             "correct_index": 0, "explanation": "Firewalls inspect packet headers and filter traffic matching authorized network security policies."},
            {"id": "e_8", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Cryptography Basics",
             "question": "How does Symmetric encryption differ fundamentally from Asymmetric encryption?",
             "options": ["Symmetric encryption uses a single shared secret key for encryption and decryption; Asymmetric uses public/private key pairs", "Symmetric encryption has no keys", "Asymmetric encryption only works on files under 1KB", "Symmetric encryption cannot be decrypted"],
             "correct_index": 0, "explanation": "Symmetric (e.g. AES) uses one shared key; Asymmetric (e.g. RSA) uses a public key to encrypt and a private key to decrypt."},
            # 2 Core CS Easy
            {"id": "cs_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Cryptographic Hashes",
             "question": "Why is a cryptographic hash function (e.g. SHA-256) termed a 'one-way' function?",
             "options": ["It is computationally infeasible to invert or reconstruct the original plaintext input from the hash digest", "It only accepts text moving in one direction", "It can only be executed once per computer reboot", "It produces random output lengths"],
             "correct_index": 0, "explanation": "One-way hash functions are designed for pre-image resistance; recovering input from digest is computationally impossible."},
            {"id": "cs_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Well-Known Ports",
             "question": "Which standard network transport port is assigned to SSH (Secure Shell) remote terminal sessions?",
             "options": ["22", "80", "443", "3306"],
             "correct_index": 0, "explanation": "Port 22 is reserved by IANA for Secure Shell (SSH) remote administrative access."}
        ]
        medium_mcqs = [
            {"id": "m_1", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "SQL Injection Defense",
             "question": "What is the industry-standard primary defense against SQL Injection vulnerabilities?",
             "options": ["Using Parameterized Queries (Prepared Statements) with bound variables", "Filtering out single quotes with regex replace", "Running database servers on non-standard ports", "Hashing database table names"],
             "correct_index": 0, "explanation": "Prepared statements send query structure and parameters separately, preventing input strings from altering SQL syntax."},
            {"id": "m_2", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Cross-Site Scripting (XSS)",
             "question": "What is the key difference between Stored XSS and Reflected XSS?",
             "options": ["Stored XSS persists the malicious script in a database or server storage; Reflected XSS reflects the payload immediately off the current HTTP request", "Stored XSS only works on mobile phones", "Reflected XSS cannot execute JavaScript", "Stored XSS does not affect web browsers"],
             "correct_index": 0, "explanation": "Stored XSS permanently stores payloads that execute when any victim views the page; Reflected XSS requires a victim to click a specially crafted link."},
            {"id": "m_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Web Security Codes",
             "question": "In web API security, what is the conceptual difference between HTTP 401 and HTTP 403 status responses?",
             "options": ["HTTP 401 indicates missing or invalid authentication credentials; HTTP 403 indicates authentication succeeded but authorization permissions are denied", "401 is server error; 403 is browser crash", "401 is for GET only; 403 is for POST only", "401 deletes cookies; 403 sets cookies"],
             "correct_index": 0, "explanation": "401 Unauthorized = unauthenticated (who are you?); 403 Forbidden = authenticated but unauthorized (you lack permission)."},
            {"id": "m_4", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Token Integrity",
             "question": "Why does a JSON Web Token (JWT) cryptographic signature prevent client-side privilege escalation (e.g. changing 'role: user' to 'role: admin')?",
             "options": ["The server verifies the signature using a secret key; altering any payload payload bytes invalidates the signature and rejects the request", "JWTs encrypt the payload so it cannot be read", "Browsers automatically delete modified tokens", "JWT signatures can only be generated by client browsers"],
             "correct_index": 0, "explanation": "Signatures are computed over header and payload with a secret; modifying claims invalidates the signature check."},
            {"id": "m_5", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "CSRF Mitigation",
             "question": "How does the 'SameSite=Strict' cookie attribute protect against Cross-Site Request Forgery (CSRF)?",
             "options": ["It prevents the browser from sending the cookie on any cross-site request initiated by third-party origins", "It deletes all session cookies every hour", "It encrypts the website URL", "It forces users to solve CAPTCHAs on every click"],
             "correct_index": 0, "explanation": "SameSite=Strict stops session cookies from attaching to cross-site requests, immunizing endpoints against CSRF."},
            {"id": "m_6", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Security Architecture",
             "question": "What is the core philosophy of a 'Zero Trust' network architecture?",
             "options": ["Never trust, always verify: every request, user, and device must be continuously authenticated and authorized regardless of location", "Trust all connections inside the corporate office firewall", "Block all outbound internet access permanently", "Disable multi-factor authentication"],
             "correct_index": 0, "explanation": "Zero Trust assumes hostile network conditions everywhere and verifies every interaction continuously."},
            {"id": "m_7", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Vulnerability Management",
             "question": "What does a Common Vulnerabilities and Exposures (CVE) identifier signify in security operations?",
             "options": ["A standardized public dictionary identifier for a specific publicly disclosed cybersecurity vulnerability", "A commercial software license key", "A password strength score", "A hardware manufacturer serial number"],
             "correct_index": 0, "explanation": "CVE identifiers (e.g. CVE-2024-1234) provide uniform nomenclature for tracking and patching vulnerabilities."},
            # 1 Core CS Medium
            {"id": "cs_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Core CS: TCP Handshake",
             "question": "What is the precise 3-step packet sequence used by TCP to establish a connection between client and server?",
             "options": ["SYN -> SYN-ACK -> ACK", "ACK -> SYN -> PING", "CONNECT -> OK -> ACCEPT", "HELLO -> VERIFY -> START"],
             "correct_index": 0, "explanation": "TCP 3-way handshake: Client sends SYN, server responds with SYN-ACK, client acknowledges with ACK."}
        ]

    else:
        # Default Full Stack Web Development
        easy_mcqs = [
            {"id": "e_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "JavaScript Array Methods",
             "question": "In JavaScript, what does 'Array.prototype.map()' return?",
             "options": ["A new array containing the results of invoking a provided callback function on every element in the original array", "The length of the original array", "A mutated original array with elements deleted", "A boolean indicating if an element exists"],
             "correct_index": 0, "explanation": "map() creates a new array populated with the results of calling a provided function on every element."},
            {"id": "e_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "JavaScript Equality",
             "question": "In JavaScript, how does strict equality (===) differ from loose equality (==)?",
             "options": ["Strict equality compares both value and type without performing implicit type coercion", "Loose equality only works on numbers", "Strict equality converts strings to booleans", "They behave identically in all cases"],
             "correct_index": 0, "explanation": "=== requires operands to have the same type and value; == performs type conversion before comparison."},
            {"id": "e_3", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "CSS Flexbox Layout",
             "question": "In CSS Flexbox, which property aligns items along the primary main axis?",
             "options": ["justify-content", "align-items", "flex-direction", "align-content"],
             "correct_index": 0, "explanation": "justify-content aligns items along the main axis; align-items aligns items along the cross axis."},
            {"id": "e_4", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "HTTP Status Codes",
             "question": "Which HTTP status code signifies that a requested resource was successfully created on the server?",
             "options": ["201 Created", "200 OK", "204 No Content", "301 Moved Permanently"],
             "correct_index": 0, "explanation": "HTTP 201 Created explicitly indicates that the request succeeded and resulted in a new resource being created."},
            {"id": "e_5", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "JavaScript Variable Scope",
             "question": "What is the scoping difference between 'let'/'const' and 'var' in modern JavaScript?",
             "options": ["'let' and 'const' are block-scoped, while 'var' is function-scoped (or globally scoped)", "'var' is block-scoped", "'const' variables can be reassigned anywhere", "'let' cannot be used inside functions"],
             "correct_index": 0, "explanation": "ES6 'let' and 'const' are bounded by the enclosing curly brace block; 'var' is hoisted and function-scoped."},
            {"id": "e_6", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Semantic HTML",
             "question": "Why is using semantic HTML tags like '<nav>', '<main>', and '<article>' preferred over generic '<div>' tags?",
             "options": ["They provide meaningful document structure that enhances accessibility for screen readers and improves SEO", "They make pages load 10x faster", "Browsers refuse to render pages with <div> tags", "They automatically style text with CSS"],
             "correct_index": 0, "explanation": "Semantic tags convey meaning and structure to browsers, search engines, and assistive screen reader technology."},
            {"id": "e_7", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "HTTP Request Methods",
             "question": "What is the primary architectural difference between an HTTP GET request and an HTTP POST request?",
             "options": ["GET is idempotent and passes parameters in the URL query string; POST carries data payloads in the request body", "GET can send files up to 10GB", "POST cannot modify server data", "GET is encrypted while POST is never encrypted"],
             "correct_index": 0, "explanation": "GET is safe and idempotent, intended for retrieval; POST carries request body payloads to create or modify state."},
            {"id": "e_8", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Data Serialization",
             "question": "In JavaScript, which standard function parses a JSON-formatted string into a native object?",
             "options": ["JSON.parse()", "JSON.stringify()", "JSON.toObject()", "Object.assign()"],
             "correct_index": 0, "explanation": "JSON.parse() deserializes a JSON string into a JavaScript value or object."},
            # 2 Core CS Easy
            {"id": "cs_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Hash Map Complexity",
             "question": "What is the average time complexity for key-value lookups in a Hash Table (Hash Map)?",
             "options": ["O(1)", "O(log N)", "O(N)", "O(N^2)"],
             "correct_index": 0, "explanation": "Hash tables compute array bucket indices in O(1) average time via hashing algorithms."},
            {"id": "cs_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Stacks & Queues",
             "question": "How does the element retrieval order of a Queue differ from that of a Stack?",
             "options": ["A Queue is FIFO (First-In, First-Out); a Stack is LIFO (Last-In, First-Out)", "A Queue is LIFO; a Stack is FIFO", "Stacks only store numbers", "Queues delete elements in random order"],
             "correct_index": 0, "explanation": "Queue is FIFO (enqueue at tail, dequeue at head); Stack is LIFO (push and pop at top)."}
        ]
        medium_mcqs = [
            {"id": "m_1", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "React Hooks & Lifecycle",
             "question": "In React, why must state and props referenced inside 'useEffect' be listed in its dependency array?",
             "options": ["To avoid stale closures where effect callbacks capture outdated variable references across re-renders", "To prevent React from compiling", "Because React throws a syntax error if dependencies exist", "To delete the component DOM node"],
             "correct_index": 0, "explanation": "Omitting referenced dependencies causes effects to close over stale state values from prior renders."},
            {"id": "m_2", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Asynchronous JavaScript",
             "question": "When using 'async/await' in JavaScript, how are promise rejections properly handled?",
             "options": ["By wrapping the awaited call inside a 'try...catch' block", "By adding an if statement check on window.onerror", "By returning false immediately", "Promises cannot be caught when using await"],
             "correct_index": 0, "explanation": "await throws rejected values as exceptions, which are caught cleanly via standard try/catch blocks."},
            {"id": "m_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "REST API Error Semantics",
             "question": "When an API client submits an invalid request body that fails schema validation (e.g. missing required field), which HTTP status code is standard?",
             "options": ["400 Bad Request (or 422 Unprocessable Entity)", "500 Internal Server Error", "200 OK with error string", "404 Not Found"],
             "correct_index": 0, "explanation": "400/422 indicates client error due to invalid payload formatting or schema validation failure."},
            {"id": "m_4", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "SQL Relational Joins",
             "question": "What is the difference between an INNER JOIN and a LEFT JOIN in SQL queries?",
             "options": ["INNER JOIN returns only rows with matches in both tables; LEFT JOIN returns all rows from the left table plus matched right rows (or NULL)", "INNER JOIN deletes unmatched records", "LEFT JOIN only works with two columns", "INNER JOIN sorts rows alphabetically"],
             "correct_index": 0, "explanation": "INNER JOIN requires matches on both sides; LEFT JOIN preserves all left rows, filling right columns with NULL when unmatched."},
            {"id": "m_5", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Browser Storage Mechanisms",
             "question": "How does HTML5 'localStorage' differ from HTTP Cookies?",
             "options": ["localStorage data persists purely client-side and is never sent automatically with HTTP requests; cookies are transmitted with every request", "localStorage expires when the browser tab closes", "Cookies can store up to 500MB of data", "localStorage cannot store strings"],
             "correct_index": 0, "explanation": "localStorage has higher storage capacity (~5-10MB) and stays client-side, reducing unnecessary HTTP header payload overhead."},
            {"id": "m_6", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Web Security: CORS",
             "question": "What is the purpose of the 'Access-Control-Allow-Origin' HTTP header in Cross-Origin Resource Sharing (CORS)?",
             "options": ["It tells the browser which external web origins are permitted to access resources returned by the server", "It encrypts client passwords in transit", "It blocks all search engine crawlers", "It bypasses database passwords"],
             "correct_index": 0, "explanation": "Browsers enforce the Same-Origin Policy; servers use Access-Control-Allow-Origin to explicitly permit cross-origin access."},
            {"id": "m_7", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "State Management Architecture",
             "question": "What does the pattern 'Lifting State Up' in React application design refer to?",
             "options": ["Moving shared state up to the closest common ancestor component so multiple child components can stay synchronized", "Storing all application data in window.global", "Uploading local state to cloud servers on every keypress", "Deleting child component props"],
             "correct_index": 0, "explanation": "Lifting state to a shared ancestor enables siblings to consume and update state via props and callbacks."},
            # 1 Core CS Medium
            {"id": "cs_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Core CS: Client-Server Protocol",
             "question": "What does it mean that the HTTP protocol is fundamentally 'stateless'?",
             "options": ["Each request is executed independently without the server automatically retaining session context from previous requests", "HTTP servers crash after each request", "HTTP cannot transfer JSON data", "HTTP requests must never return headers"],
             "correct_index": 0, "explanation": "Stateless means servers treat every request as new; session state is managed externally via cookies, tokens, or sessions."}
        ]

    coding_problems = _build_role_coding_problems(domain)
    # The bank has 10 Easy (3 pts) and 8 Medium (5 pts) items. It has no
    # genuine Hard items, so assigning a hard tag here would fabricate a tier.
    for q in easy_mcqs:
        q["difficulty"] = "easy"
        q["points"] = 3
    for q in medium_mcqs[:8]:
        q["difficulty"] = "medium"
        q["points"] = 5

    all_mcqs = easy_mcqs + medium_mcqs[:8]

    if candidate_seed:
        rnd = random.Random(f"{candidate_seed}_{domain}")
        shuffled_mcqs = []
        for mcq in all_mcqs:
            opts = list(mcq["options"])
            orig_correct = opts[mcq["correct_index"]]
            rnd.shuffle(opts)
            new_idx = opts.index(orig_correct)
            mcq_copy = dict(mcq)
            mcq_copy["options"] = opts
            mcq_copy["correct_index"] = new_idx
            shuffled_mcqs.append(mcq_copy)
        all_mcqs = shuffled_mcqs

    return all_mcqs, coding_problems


def _generate_bank_questions(role_title: str | None, candidate_seed: str = "") -> tuple[list[dict], list[dict]]:
    """Returns the 18 honest bank MCQs (10 Easy, 8 Medium, 0 Hard) and 2 coding problems."""
    return _get_fallback_questions(None, role_title, candidate_seed=candidate_seed)


# --------------------------------------------------------------------------
# Role Blueprints & Prompt Specifications
# --------------------------------------------------------------------------

ROLE_BLUEPRINTS = {
    "cloud_devops": {
        "title": "Cloud DevOps Engineer",
        "keywords": ["cloud", "devops", "sre", "infrastructure", "platform", "kubernetes"],
        "domain_counts": {
            "cloud_fundamentals": 3,
            "kubernetes": 2,
            "docker": 2,
            "cicd_gitops": 2,
            "terraform_iac": 2,
            "linux_bash": 1,
            "networking_http": 1,
            "monitoring": 1,
            "git": 1,
        },
        "core_cs": ["os_fundamentals", "networking_basics", "dsa_concepts"],
        "coding_theme": "logs, deployments, service dependencies, configs",
        "coding_hints": {
            "q19_easy": "array/hashmap log parser (e.g. identify top error status codes or frequent failing IPs from server log strings)",
            "q20_medium": "greedy scheduling, sorting, or stack (e.g. count overlapping deployment maintenance windows from parallel start/end arrays, or schedule container pods across node CPU allocations)",
        },
    },
    "aiml_engineer": {
        "title": "AI/ML Engineer",
        "keywords": ["ai", "ml", "machine learning", "deep learning", "nlp", "computer vision", "data science"],
        "domain_counts": {
            "ml_fundamentals": 3,
            "deep_learning": 3,
            "classical_algorithms": 2,
            "data_preprocessing_features": 2,
            "ml_frameworks": 2,
            "nlp_or_cv": 2,
            "mlops": 1,
        },
        "core_cs": ["dsa_concepts", "math_for_ml", "python_internals"],
        "coding_theme": "predictions, scores, datasets, nearest neighbors",
        "coding_hints": {
            "q19_easy": "array/hashmap metric calculator (e.g. precision, recall, or confusion matrix tally from prediction arrays)",
            "q20_medium": "two_pointers, heap, or top-K selection (e.g. nearest neighbor thresholding, vector distance ranking, or top-K score boundary filtering)",
        },
    },
    "cybersecurity_engineer": {
        "title": "Cybersecurity Engineer",
        "keywords": ["security", "cyber", "infosec", "soc", "penetration", "vulnerability", "threat"],
        "domain_counts": {
            "network_security": 3,
            "web_app_security": 3,
            "cryptography": 2,
            "vuln_threat_mgmt": 2,
            "iam_authentication": 2,
            "incident_response_siem": 2,
            "os_cloud_hardening": 1,
        },
        "core_cs": ["networking_basics", "os_fundamentals", "linux"],
        "coding_theme": "logs, IPs, login attempts, rate limits, strings/passwords",
        "coding_hints": {
            "q19_easy": "hashmap or string sanitizer (e.g. detect brute force IPs with > N failed login attempts)",
            "q20_medium": "stack or graph/tree traversal (e.g. directory traversal path canonicalization or IAM cyclic permission graph validation)",
        },
    },
    "data_science_engineer": {
        "title": "Data Science Engineer",
        "keywords": ["data science", "data engineer", "analytics", "sql", "warehouse", "etl"],
        "domain_counts": {
            "statistics_probability": 3,
            "sql": 3,
            "data_wrangling": 3,
            "ml_basics": 2,
            "eda_visualization": 2,
            "pipelines_warehousing": 1,
            "ab_testing": 1,
        },
        "core_cs": ["dsa_concepts", "python", "dbms"],
        "coding_theme": "records, sales series, streams, aggregation",
        "coding_hints": {
            "q19_easy": "hashmap or array aggregation (e.g. summarize transactions by category and compute running totals)",
            "q20_medium": "two_pointers or greedy binning (e.g. pair closest sales milestones or merge continuous activity ranges from parallel start/end arrays)",
        },
    },
    "full_stack_developer": {
        "title": "Full Stack Developer",
        "keywords": ["full stack", "frontend", "backend", "web", "react", "node", "javascript", "developer"],
        "domain_counts": {
            "javascript_typescript": 3,
            "react_frontend": 3,
            "node_express_backend": 3,
            "databases": 2,
            "html_css": 1,
            "web_fundamentals": 1,
            "deployment_git_testing": 2,
        },
        "core_cs": ["dsa_concepts", "dbms", "networking_or_os_basics"],
        "coding_theme": "orders, users, caching, booking slots, strings",
        "coding_hints": {
            "q19_easy": "hashmap or string validation (e.g. validate checkout payload keys and deduplicate user roles)",
            "q20_medium": "stack or two_pointers (e.g. validate nested JSX/HTML tags or merge overlapping booking windows from parallel start/end arrays)",
        },
    },
}


def _get_role_blueprint(role_title: str) -> dict:
    t_lower = (role_title or "").lower()
    for bp in ROLE_BLUEPRINTS.values():
        if any(kw in t_lower for kw in bp["keywords"]):
            return bp
    return ROLE_BLUEPRINTS["cloud_devops"]


# --------------------------------------------------------------------------
# Dynamic Generation via Gemini API
# --------------------------------------------------------------------------

def _prior_question_stems_for_role(application_id: str, limit: int = 160) -> list[str]:
    """Question stems already served for this role, including this candidate.

    Fed into generation as an exclusion list.  Without it the model keeps
    regenerating the same canonical fact per sub-topic (OSI layer, Docker
    ENTRYPOINT, multi-stage builds) on every attempt for a role, which is the
    "same questions again" complaint.

    The current application is included deliberately: a reconduct must avoid
    the questions from the attempt it is replacing.  Those are archived in
    ``previous_packages`` before the new package is generated.  MCQs store
    their stem in ``description``, so reading only ``question``/``title`` used
    to miss almost every MCQ.
    """
    try:
        sb = get_supabase()
        app_rows = (
            sb.table("applications")
            .select("job_role_id")
            .eq("id", application_id)
            .limit(1)
            .execute()
            .data
            or []
        )
        role_id = app_rows[0].get("job_role_id") if app_rows else None
        if not role_id:
            return []
        role_app_ids = [
            row["id"]
            for row in (
                sb.table("applications")
                .select("id")
                .eq("job_role_id", role_id)
                .limit(200)
                .execute()
                .data
                or []
            )
            if row.get("id")
        ]
        if not role_app_ids:
            return []
        round_rows = (
            sb.table("application_rounds")
            .select("details")
            .eq("round_number", 2)
            .in_("application_id", role_app_ids)
            .execute()
            .data
            or []
        )

        seen: set[str] = set()
        stems: list[str] = []

        def add_question(question) -> None:
            if not isinstance(question, dict):
                return
            text = str(
                question.get("question")
                or question.get("description")
                or question.get("title")
                or ""
            ).strip()
            if not text:
                return
            topic = str(question.get("topic") or "").strip()
            q_type = str(question.get("type") or "").strip()
            prefix = "/".join(part for part in (q_type, topic) if part)
            label = f"[{prefix}] {text}" if prefix else text
            key = label.lower()
            if key in seen:
                return
            seen.add(key)
            stems.append(label[:260])

        for round_row in round_rows:
            details = round_row.get("details") or {}
            for question in details.get("questions") or []:
                add_question(question)
            for key in ("package_history", "previous_packages"):
                for package in details.get(key) or []:
                    if not isinstance(package, dict):
                        continue
                    for question in package.get("questions") or []:
                        add_question(question)
        return stems[-limit:]
    except Exception as exc:  # pragma: no cover - best effort enrichment
        logger.warning("Could not load prior questions for role of app %s: %s", application_id, exc)
        return []


def _generate_dynamic_questions_via_gemini(
    role_title: str,
    role_description: str,
    skills_required: list[str],
    application_id: str,
    candidate_name: str = "",
) -> tuple[list[dict], list[dict], dict] | None:
    """Uses Gemini API with parallel Call 1 (MCQs) and Call 2 (Coding) + validation to synthesize a 20-question set.

    Returns ``(mcqs, coding, audit_meta)``.  ``audit_meta["source"]`` truthfully
    describes the mix of LLM-generated and static-bank content, so callers must
    not assume the presence of this tuple means every question came from the
    LLM.  ``None`` means no package could be produced at all.
    """
    settings = get_settings()
    if not settings.gemini_api_key:
        logger.warning("No GEMINI_API_KEY configured. Skipping dynamic question generation.")
        record_fallback(application_id, role_title, "full", "config", "No GEMINI_API_KEY configured")
        return None

    # Coding problems must be verified by executing the model's reference
    # solution. Without an isolated runner there is no safe way to produce a
    # coding section, so fail closed instead of falling back to the bank.
    ensure_code_execution_available()

    bp = _get_role_blueprint(role_title)
    overall_start = time.time()

    try:
        from backend.services.quiz_generator import generate_dynamic_assessment_parallel

        mcqs, coding, audit_meta = generate_dynamic_assessment_parallel(
            role_title=role_title,
            role_description=role_description,
            skills_required=skills_required,
            application_id=application_id,
            blueprint=bp,
            fallback_mcq_provider=_get_fallback_questions,
            fallback_coding_provider=_build_role_coding_problems,
            candidate_name=candidate_name,
            prior_question_stems=_prior_question_stems_for_role(application_id),
        )

        gen_latency = round(time.time() - overall_start, 2)
        model = audit_meta.get("model_used") or settings.gemini_model or "gemini-flash-lite-latest"
        source = audit_meta.get("source") or "fallback_pool"
        llm_mcq_count = int(audit_meta.get("llm_mcq_count") or 0)
        bank_mcq_count = int(audit_meta.get("bank_mcq_count") or 0)
        llm_coding_count = int(audit_meta.get("llm_coding_count") or 0)
        bank_coding_count = int(audit_meta.get("bank_coding_count") or 0)
        fallback_records = audit_meta.get("fallback_records") or []
        gate_meta = audit_meta.get("mcq_quality_gate") or {}
        # Keep the concrete rejection reason: without it a bank-substituted
        # coding slot is indistinguishable from a model outage.
        fallback_reasons = " | ".join(
            f"{r.get('component')}/{r.get('slot_id')}: {r.get('reason')}"
            for r in fallback_records
        )

        if source == "gemini_dynamic":
            mode = "DYNAMIC (LLM)"
            status = "SUCCESS"
            log = logger.info
        elif source == "mixed":
            mode = "MIXED (LLM + BANK)"
            status = "PARTIAL"
            log = logger.warning
        else:
            mode = "FALLBACK (BANK)"
            status = "FALLBACK"
            log = logger.warning

        log(
            "[ASSESSMENT-GEN] %s: %d LLM MCQs + %d bank MCQs, %d LLM coding + %d bank coding in %.2fs [Model: %s]",
            status,
            llm_mcq_count,
            bank_mcq_count,
            llm_coding_count,
            bank_coding_count,
            gen_latency,
            model,
        )
        _log_assessment_telemetry(
            application_id=application_id,
            candidate_name=candidate_name,
            role_title=role_title,
            mode=mode,
            model_used=model,
            latency_sec=gen_latency,
            status=status,
            mcq_count=len(mcqs),
            coding_count=len(coding),
            details=(
                f"source={source}; "
                f"llm_mcqs={llm_mcq_count}; bank_mcqs={bank_mcq_count}; "
                f"llm_coding={llm_coding_count}; bank_coding={bank_coding_count}; "
                f"gate_rejections={int(gate_meta.get('initial_rejections') or 0)}; "
                f"gate_revised={int(gate_meta.get('revised_accepted') or 0)}; "
                f"gate_bank={int(gate_meta.get('bank_fallback_count') or 0)}; "
                f"fallback_records={len(fallback_records)}; "
                f"fallback_reasons={fallback_reasons[:600]}"
            ),
        )
        return mcqs, coding, audit_meta
    except CodeExecutionDisabled:
        # The runner disappeared or was never available. Never substitute bank
        # coding content: the resulting package could not be submitted.
        raise
    except AssessmentGenerationError:
        # Fail closed: a partially approved package must never be replaced by
        # ungated bank questions.
        raise
    except Exception as exc:
        gen_latency = round(time.time() - overall_start, 2)
        record_fallback(application_id, role_title, "full", "all", f"Dynamic generation failure: {exc}")
        logger.warning("Dynamic question generation failed via call_llm in %.2fs for app '%s': %s", gen_latency, application_id, exc)
        return None


def _build_or_load_assessment_package(application: dict, role: dict) -> dict:
    """Serializes package generation per application, then builds or loads it."""
    application_id = application["id"]
    with _package_lock_for(application_id):
        return _build_or_load_assessment_package_locked(application, role)


def _build_or_load_assessment_package_locked(application: dict, role: dict) -> dict:
    """Prepares or retrieves the locked 20-question package for the application."""
    application_id = application["id"]
    role_slug = (role or {}).get("slug")
    role_title = (role or {}).get("title") or "Technical Engineer"
    role_desc = (role or {}).get("description") or ""
    skills = (role or {}).get("skills_required") or []

    # Check DB if round 2 already exists
    round_result = (
        get_supabase()
        .table("application_rounds")
        .select("*")
        .eq("application_id", application_id)
        .eq("round_number", 2)
        .execute()
    )
    existing_round = round_result.data[0] if round_result.data else None
    existing_details = (existing_round.get("details") or {}) if existing_round else {}

    # Check if this candidate already has an active or completed assessment session
    if existing_details.get("questions") and existing_details.get("solutions"):
        status = existing_round.get("round_status")
        has_started = bool(
            existing_round.get("started_at")
            or existing_details.get("in_progress")
            or existing_details.get("assessment_started_at")
        )
        is_completed = status in {"Passed", "Failed", "Under Review"} or bool(existing_details.get("completed_at"))
        # A package is safe to reuse only when its MCQs actually came from the
        # LLM.  "mixed" can also mean "2 LLM coding problems + all 18 MCQs from
        # the static bank" (e.g. Call 1 failed while Call 2 succeeded); caching
        # that as ready is what made every candidate see the same bank MCQs.
        is_fallback_source = (
            existing_details.get("source") not in {"gemini_dynamic", "mixed"}
            or not _package_has_llm_mcqs(existing_details)
        )

        # If candidate already completed the assessment, lock package and preserve review history
        if is_completed:
            return {
                "round": existing_round,
                "questions": existing_details["questions"],
                "solutions": existing_details["solutions"],
                "time_limit_minutes": existing_details.get("time_limit_minutes", TIME_LIMIT_MINUTES),
                "threshold_score": existing_details.get("threshold_score", PASS_THRESHOLD_SCORE),
            }

        # Never swap questions under a candidate whose 60-minute clock is already
        # running, regardless of how the package was generated.
        if has_started:
            return {
                "round": existing_round,
                "questions": existing_details["questions"],
                "solutions": existing_details["solutions"],
                "time_limit_minutes": existing_details.get("time_limit_minutes", TIME_LIMIT_MINUTES),
                "threshold_score": existing_details.get("threshold_score", PASS_THRESHOLD_SCORE),
            }

        # If dynamic questions were already generated cleanly and the session is
        # locked, reuse them. ``reconducted_at`` is an audit timestamp, not a
        # reason to regenerate forever: keeping it in this guard made every GET
        # after a reconduct replace the package under the candidate.
        if (
            not is_fallback_source
            and existing_details.get("session_locked")
        ):
            evidence_problem = _package_gate_evidence_problem(existing_details)
            if not evidence_problem:
                return {
                    "round": existing_round,
                    "questions": existing_details["questions"],
                    "solutions": existing_details["solutions"],
                    "time_limit_minutes": existing_details.get("time_limit_minutes", TIME_LIMIT_MINUTES),
                    "threshold_score": existing_details.get("threshold_score", PASS_THRESHOLD_SCORE),
                }
            # A cached package from the pre-guard code cannot be reused. Fall
            # through to regenerate; the old package is archived below before
            # the active copy is replaced.
            logger.warning(
                "[QUIZ] Cached package for app %s failed the evidence guard; regenerating: %s",
                application_id,
                evidence_problem,
            )

    # A package can only be generated when the isolated runner is ready to
    # verify the model's reference solutions. This check happens before the
    # current package is archived so a failed build never destroys state.
    ensure_code_execution_available()

    # Preserve the package currently stored before replacing it. If a request
    # already handed this package to a candidate, submission can still resolve
    # its ``package_id`` and score the exact questions the candidate saw.
    existing_details = _archive_active_package(dict(existing_details))

    # Otherwise, synthesize a dynamic question set via Gemini for this candidate
    dynamic = _generate_dynamic_questions_via_gemini(
        role_title=role_title,
        role_description=role_desc,
        skills_required=skills,
        application_id=application_id,
        candidate_name=application.get("candidate_name", "")
    )
    if not dynamic:
        raise AssessmentGenerationError(
            "Round 2 generation did not produce a fully approved assessment. "
            "No unapproved bank package will be served. Retry generation."
        )
    mcqs, coding, audit_meta = dynamic
    generation_source = audit_meta.get("source") or "fallback_pool"

    # Enforce strict 20-slot blueprint tier ordering:
    # Q1-10: 10 Easy MCQs
    # Q11-15: 5 Medium MCQs
    # Q16-18: 3 Hard MCQs
    # Q19: Coding Easy
    # Q20: Coding Easy-Medium
    easy = [q for q in mcqs if str(q.get("difficulty") or "medium").strip().lower() == "easy"]
    medium = [q for q in mcqs if str(q.get("difficulty") or "medium").strip().lower() == "medium"]
    hard = [q for q in mcqs if str(q.get("difficulty") or "medium").strip().lower() == "hard"]

    # Never promote a medium question into a hard slot. The hard tier carries
    # 45% of the MCQ weight, so relabelling a medium item silently changes both
    # the difficulty mix and the candidate's score. If a tier is short, fail
    # closed and let generation retry.
    if len(easy) < 10 or len(medium) < 5 or len(hard) < 3:
        raise AssessmentGenerationError(
            "Round 2 generation produced an incomplete difficulty mix "
            f"(easy={len(easy)}, medium={len(medium)}, hard={len(hard)}); "
            "the package requires 10 easy, 5 medium, and 3 gate-approved hard "
            "questions. Retry generation."
        )

    rnd = random.Random(f"{application_id}_{_now()}")
    rnd.shuffle(easy)
    rnd.shuffle(medium)
    rnd.shuffle(hard)

    ordered_questions = easy[:10] + medium[:5] + hard[:3] + coding[:2]

    # Defense in depth: the generator already refuses unapproved items, but a
    # stored package must also be able to prove every served MCQ passed the
    # gate. A duplicate id would also break the evidence mapping, so reject it
    # before the public-id suffixing loop can create an unevidenced q_N_2.
    gate_meta = audit_meta.get("mcq_quality_gate") or {}
    approved_ids = {
        str(record.get("slot"))
        for record in gate_meta.get("questions") or []
        if isinstance(record, dict) and record.get("accepted") is True
    }
    served_mcqs = [
        q for q in ordered_questions if q.get("type", "mcq") == "mcq"
    ]
    served_ids = [str(q.get("id") or "") for q in served_mcqs]
    if len(served_ids) != len(set(served_ids)):
        raise AssessmentGenerationError(
            "Round 2 package contains duplicate MCQ ids and cannot be tied to "
            "stored gate evidence. Retry generation."
        )
    missing_evidence = [
        q_id or "?" for q_id in served_ids if q_id not in approved_ids
    ]
    if missing_evidence:
        raise AssessmentGenerationError(
            "Round 2 package is missing stored quality-gate evidence for: "
            + ", ".join(missing_evidence)
            + ". Retry generation."
        )

    # Assign sequential 1-20 indexing
    public_questions = []
    solutions = {}
    used_ids: set[str] = set()

    for idx, q in enumerate(ordered_questions, start=1):
        # Duplicate question ids from the model would make two questions share
        # one answer key; suffix repeats instead of letting solutions collide.
        base_id = str(q.get("id") or f"q_{idx}")
        q_id = base_id
        suffix = 2
        while q_id in used_ids:
            q_id = f"{base_id}_{suffix}"
            suffix += 1
        used_ids.add(q_id)
        q_type = q.get("type", "mcq")
        q_diff = str(q.get("difficulty") or "medium").lower()

        # Calibration: 18 MCQs = 70 pts (10 Easy @ 3, 5 Medium @ 5, 3 Hard @ 5)
        # 2 Coding = 30 pts (Easy @ 12, Medium/Hard @ 18)
        default_pts = (12 if q_diff == "easy" else 18) if q_type == "coding" else (3 if q_diff == "easy" else 5)
        q_pts = q.get("points") or default_pts

        public_q = {
            "index": idx,
            "id": q_id,
            "type": q_type,
            "difficulty": q_diff,
            "points": q_pts,
            "topic": q.get("topic", "Technical"),
            "title": q.get("title") or q.get("question", "")[:60],
            "description": q.get("description") or q.get("question"),
        }

        if q_type == "mcq":
            public_q["options"] = q.get("options", [])
            solutions[q_id] = {
                "type": "mcq",
                "correct_index": q.get("correct_index", 0),
                "explanation": q.get("explanation", ""),
                "points": q_pts,
            }
        elif q_type == "coding":
            public_q["constraints"] = q.get("constraints", [])
            public_q["examples"] = q.get("examples", [])
            public_q["starter_code"] = q.get("starter_code", {})
            # Parameter names let the candidate UI render each sample input as
            # ``logs = [...], threshold = 2`` instead of one opaque JSON blob.
            # Bank/legacy problems have no signature; derive it from their
            # starter code so strict dispatch works for every package.
            coding_signature = q.get("signature") or infer_coding_signature(q)
            public_q["parameters"] = coding_signature.get("parameters") or []
            public_q["signature"] = coding_signature
            public_q["test_cases"] = q.get("test_cases", [])
            public_q["hidden_test_cases_count"] = len(q.get("hidden_test_cases", []))
            solutions[q_id] = {
                "type": "coding",
                "test_cases": q.get("test_cases", []),
                "hidden_test_cases": q.get("hidden_test_cases", []),
                "points": q_pts,
                "title": q.get("title"),
                # The runner must call the function the candidate was given,
                # not a hardcoded ``solution`` name.
                "signature": coding_signature,
            }

        public_questions.append(public_q)

    now_str = _now()
    # Preserve recruiter/session metadata from the previous package but drop
    # stale attempt results (score, breakdown, proctoring, completion flags).
    # The previous implementation replaced the whole details object, which
    # erased proctoring and generation provenance on regeneration.
    preserved_keys = (
        "shortlisted_at",
        "expires_at",
        "reconducted_at",
        "reconducted_by",
        "reconduct_reason",
        "issue_pending",
        "evicted",
        "eviction_reason",
        "categories",
        "package_version",
        "previous_packages",
    )
    package_details = {
        key: existing_details[key]
        for key in preserved_keys
        if key in existing_details
    }
    package_details.update({
        "package_id": _new_package_id(),
        "package_history": existing_details.get("package_history") or [],
        "questions": public_questions,
        "solutions": solutions,
        "total_questions": len(public_questions),
        "time_limit_minutes": TIME_LIMIT_MINUTES,
        "threshold_score": PASS_THRESHOLD_SCORE,
        "generated_at": now_str,
        "session_locked": True,
        "generation_status": "ready",
        "source": generation_source,
        "seed": audit_meta.get("seed") or f"{application_id}_{role_title}",
        "prompt_version": audit_meta.get("prompt_version") or ROUND2_PROMPT_VERSION,
        "model_used": audit_meta.get("model_used") or get_settings().gemini_model or "gemini-flash-lite-latest",
        "fallback_records": audit_meta.get("fallback_records") or get_fallback_records(application_id),
        "llm_mcq_count": int(audit_meta.get("llm_mcq_count") or 0),
        "bank_mcq_count": int(audit_meta.get("bank_mcq_count") or 0),
        "llm_coding_count": int(audit_meta.get("llm_coding_count") or 0),
        "bank_coding_count": int(audit_meta.get("bank_coding_count") or 0),
        "prior_question_count": int(audit_meta.get("prior_question_count") or 0),
        "mcq_quality_gate": audit_meta.get("mcq_quality_gate") or {},
    })
    if existing_details.get("expires_at"):
        package_details["expires_at"] = existing_details["expires_at"]
    else:
        package_details["expires_at"] = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()

    round_record = {
        "application_id": application_id,
        "round_number": 2,
        "round_type": "Technical Quiz",
        "round_status": existing_round.get("round_status") if existing_round else "Pending",
        "pass_mark": PASS_THRESHOLD_SCORE,
        "score": existing_round.get("score") if existing_round else None,
        "details": package_details,
    }

    get_supabase().table("application_rounds").upsert(
        round_record, on_conflict="application_id,round_number"
    ).execute()

    return {
        "round": round_record,
        "questions": public_questions,
        "solutions": solutions,
        "time_limit_minutes": TIME_LIMIT_MINUTES,
        "threshold_score": PASS_THRESHOLD_SCORE,
    }


def _resolve_package_snapshot(
    application: dict,
    role: dict,
    existing_round: dict | None,
    existing_details: dict,
    package_id: str | None = None,
) -> tuple[dict, dict, bool]:
    """Returns the package to score, its active metadata, and a history flag.

    ``package_id`` identifies the package the candidate actually loaded. When
    it matches an entry in ``package_history`` the older snapshot is scored
    instead of the active package. An unknown ID is rejected rather than
    silently scoring different questions.
    """
    existing_details = existing_details if isinstance(existing_details, dict) else {}
    requested = str(package_id or "").strip()
    active_questions = existing_details.get("questions")
    active_solutions = existing_details.get("solutions")

    if active_questions and active_solutions:
        active_id = _ensure_package_id(existing_details)
        if not requested or requested == active_id:
            return (
                {
                    "round": existing_round or {},
                    "questions": active_questions,
                    "solutions": active_solutions,
                    "time_limit_minutes": existing_details.get("time_limit_minutes", TIME_LIMIT_MINUTES),
                    "threshold_score": existing_details.get("threshold_score", PASS_THRESHOLD_SCORE),
                },
                existing_details,
                False,
            )

    if requested:
        for entry in existing_details.get("package_history") or []:
            if not isinstance(entry, dict) or entry.get("package_id") != requested:
                continue
            if not (entry.get("questions") and entry.get("solutions")):
                continue
            return (
                {
                    "round": existing_round or {},
                    "questions": entry["questions"],
                    "solutions": entry["solutions"],
                    "time_limit_minutes": existing_details.get("time_limit_minutes", TIME_LIMIT_MINUTES),
                    "threshold_score": existing_details.get("threshold_score", PASS_THRESHOLD_SCORE),
                },
                existing_details,
                True,
            )
        raise HTTPException(
            status_code=409,
            detail={
                "code": "package_changed",
                "message": (
                    "This assessment package is no longer available. Reload the "
                    "assessment and try again."
                ),
            },
        )

    # Legacy clients do not send a package id. Fall back to the active package
    # (building it only if the round has no complete package yet).
    pkg = _build_or_load_assessment_package(application, role)
    resolved_details = (pkg.get("round") or {}).get("details") or existing_details
    return pkg, resolved_details, False


# --------------------------------------------------------------------------
# Background Assessment Generation Queue & Worker
# --------------------------------------------------------------------------

_generation_queue = queue.Queue(maxsize=500)
_queued_ids = set()
_queue_lock = threading.Lock()
_worker_started = False


def _ensure_worker_started():
    global _worker_started
    with _queue_lock:
        if not _worker_started:
            worker_thread = threading.Thread(
                target=_queue_worker_loop,
                daemon=True,
                name="QuizGenWorker",
            )
            worker_thread.start()
            _worker_started = True
            logger.info("[QUIZ-QUEUE] Background assessment generation worker thread started.")


def _queue_worker_loop():
    while True:
        try:
            item = _generation_queue.get()
            if item is None:
                break
            app_id, role = item
            with _queue_lock:
                _queued_ids.discard(app_id)
            _process_pregeneration(app_id, role)
        except Exception as exc:
            logger.error("[QUIZ-QUEUE] Unhandled error in queue worker: %s", exc)
        finally:
            _generation_queue.task_done()


def _package_has_llm_mcqs(details: dict | None) -> bool:
    """True when a stored package contains real LLM-generated MCQs.

    A package whose MCQs all came from the static bank must not be treated as
    finished work, otherwise the candidate is served the same 18 bank questions
    forever. Packages predating the counter are assumed to be fine.
    """
    details = details or {}
    count = details.get("llm_mcq_count")
    return count is None or int(count or 0) > 0


def _package_gate_evidence_problem(details: dict | None) -> str | None:
    """Returns why a stored package cannot prove its MCQ gate evidence.

    The package builder refuses to create an MCQ without an accepted gate
    record, but packages built by older code were cached and then served
    directly. Reusing one of those packages would bypass the gate entirely, so
    a not-started cached package must be able to prove that every served MCQ
    has accepted evidence at the tier it is served at.
    """
    details = details or {}
    mcqs = [
        question
        for question in details.get("questions") or []
        if isinstance(question, dict) and question.get("type", "mcq") == "mcq"
    ]
    if not mcqs:
        return None

    accepted_tiers: dict[str, set[str]] = {}
    gate_meta = details.get("mcq_quality_gate") or {}
    for record in gate_meta.get("questions") or []:
        if not isinstance(record, dict) or record.get("accepted") is not True:
            continue
        slot = str(record.get("slot") or "").strip()
        if not slot:
            continue
        accepted_tiers.setdefault(slot, set()).add(
            str(record.get("tier") or "").strip().lower()
        )

    missing: list[str] = []
    mistiered: list[str] = []
    for question in mcqs:
        question_id = str(question.get("id") or "").strip()
        served_tier = str(question.get("difficulty") or "").strip().lower()
        tiers = accepted_tiers.get(question_id)
        if not tiers:
            missing.append(question_id or "?")
            continue
        if served_tier not in tiers:
            accepted = ", ".join(sorted(tier or "unstated" for tier in tiers))
            mistiered.append(
                f"{question_id} (served {served_tier or 'unstated'}, accepted {accepted})"
            )

    if not missing and not mistiered:
        return None

    problems: list[str] = []
    if missing:
        problems.append(
            "no accepted gate record for " + ", ".join(missing)
        )
    if mistiered:
        problems.append("tier mismatch for " + ", ".join(mistiered))
    return (
        "Cached Round 2 package cannot be served: "
        + "; ".join(problems)
        + ". Retry generation."
    )


def _invalidate_unevidenced_cached_package(details: dict | None) -> dict:
    """Archives a stale package and clears it from the active serve path."""
    archived = _archive_active_package(dict(details or {}))
    for key in (
        "questions",
        "solutions",
        "package_id",
        "total_questions",
        "generated_at",
        "session_locked",
        "in_progress",
        "mcq_quality_gate",
    ):
        archived.pop(key, None)
    return archived


def enqueue_assessment_generation(application_id: str, role: dict | None = None) -> bool:
    """Enqueues an application for background question generation if not already generated."""
    _ensure_worker_started()
    with _queue_lock:
        if application_id in _queued_ids:
            return False
        _queued_ids.add(application_id)

    # Mark generation_status as 'queued' in DB if record exists
    try:
        round_res = (
            get_supabase()
            .table("application_rounds")
            .select("details,round_status")
            .eq("application_id", application_id)
            .eq("round_number", 2)
            .execute()
        )
        existing = round_res.data[0] if round_res.data else None
        details = (existing.get("details") or {}) if existing else {}

        # Don't re-enqueue if already ready with both questions, solutions, and
        # at least some LLM-generated MCQs.
        if (
            details.get("questions")
            and details.get("solutions")
            and details.get("generation_status") == "ready"
            and _package_has_llm_mcqs(details)
        ):
            with _queue_lock:
                _queued_ids.discard(application_id)
            return False

        runner = code_execution_status()
        if not runner.get("available"):
            reason = str(runner.get("reason") or RUNNER_UNAVAILABLE_MESSAGE)
            if (
                details.get("generation_status") != "runner_unavailable"
                or details.get("generation_error") != reason
            ):
                _store_runner_unavailable(
                    application_id, existing, details, reason
                )
            with _queue_lock:
                _queued_ids.discard(application_id)
            return False

        details["generation_status"] = "queued"
        get_supabase().table("application_rounds").upsert(
            {
                "application_id": application_id,
                "round_number": 2,
                "round_type": "Technical Quiz",
                "round_status": existing.get("round_status") if existing else "Pending",
                "pass_mark": PASS_THRESHOLD_SCORE,
                "details": details,
            },
            on_conflict="application_id,round_number",
        ).execute()
    except Exception as exc:
        logger.warning("[QUIZ-QUEUE] Could not set status to queued for app %s: %s", application_id, exc)

    _generation_queue.put((application_id, role))
    logger.info("[QUIZ-QUEUE] Enqueued app %s for assessment pre-generation. Queue size: %d", application_id, _generation_queue.qsize())
    return True


def _process_pregeneration(application_id: str, role: dict | None = None):
    logger.info("[QUIZ-QUEUE] Worker processing app %s...", application_id)
    existing: dict | None = None
    details: dict = {}
    try:
        round_res = (
            get_supabase()
            .table("application_rounds")
            .select("details,round_status")
            .eq("application_id", application_id)
            .eq("round_number", 2)
            .execute()
        )
        existing = round_res.data[0] if round_res.data else None
        details = (existing.get("details") or {}) if existing else {}
        if (
            details.get("questions")
            and details.get("solutions")
            and details.get("generation_status") == "ready"
            and _package_has_llm_mcqs(details)
        ):
            logger.info("[QUIZ-QUEUE] App %s already has ready questions and solutions. Skipping.", application_id)
            return

        details["generation_status"] = "generating"
        get_supabase().table("application_rounds").upsert(
            {
                "application_id": application_id,
                "round_number": 2,
                "round_type": "Technical Quiz",
                "round_status": existing.get("round_status") if existing else "Pending",
                "pass_mark": PASS_THRESHOLD_SCORE,
                "details": details,
            },
            on_conflict="application_id,round_number",
        ).execute()

        application = fetch_application(application_id)
        if not role:
            try:
                role = fetch_role(application["job_role_id"])
            except Exception:
                role = {}

        _build_or_load_assessment_package(application, role)
        logger.info("[QUIZ-QUEUE] Successfully pre-generated assessment for app %s (Status: READY)", application_id)

        # Once assessment package is 100% ready in DB, advance stage and notify candidate
        try:
            get_supabase().table("applications").update({
                "decision_status": "Shortlisted",
                "current_stage": "Technical Quiz",
                "current_round_number": 2,
            }).eq("id", application_id).execute()

            from backend.services.email_service import send_round2_invitation_email
            from backend.services.applications import _fetch_profile
            candidate_profile = _fetch_profile(application.get("candidate_id"))
            if candidate_profile and candidate_profile.get("email"):
                send_round2_invitation_email(
                    candidate_email=candidate_profile["email"],
                    candidate_name=candidate_profile.get("full_name") or "Candidate",
                    role_title=role.get("title") if role else "Technical Role",
                    application_id=application_id,
                    expires_at=details.get("expires_at") or "",
                )
        except Exception as notify_err:
            logger.warning("[QUIZ-QUEUE] Error dispatching invitation after ready: %s", notify_err)

    except CodeExecutionDisabled as exc:
        # Fail closed. Do not fall back to the static bank: its coding section
        # could not be submitted while the runner is unavailable.
        logger.warning(
            "[QUIZ-QUEUE] Pre-generation blocked for app %s: %s",
            application_id,
            exc,
        )
        _store_runner_unavailable(application_id, existing, details, str(exc))
        return
    except AssessmentGenerationError as exc:
        logger.warning(
            "[QUIZ-QUEUE] Generation failed closed for app %s: %s",
            application_id,
            exc,
        )
        _store_generation_failure(
            application_id,
            existing,
            details,
            str(exc),
            retryable=getattr(exc, "retryable", True),
        )
        return
    except Exception as exc:
        # Unexpected generation errors also fail closed: no fallback package is
        # built here, because any package produced from the raw bank would be
        # ungated.
        logger.error(
            "[QUIZ-QUEUE] Unexpected pre-generation failure for app %s: %s",
            application_id,
            exc,
        )
        _store_generation_failure(
            application_id,
            existing,
            details,
            f"Round 2 generation failed: {exc}. Retry generation.",
            retryable=True,
        )
        return


_TERMINAL_ROUND2_STATUSES = {"Passed", "Failed"}


def _effective_round2_status(existing_round: dict | None, details: dict | None) -> str:
    """Returns the decision a candidate should see after any recruiter override.

    Promotion writes the top-level ``round_status`` as ``Passed`` but legacy
    rows can still carry ``Under Review``/``passed=False`` in ``details``.
    ``final_decision`` is authoritative when present; otherwise a terminal
    top-level status wins over a non-terminal details status.
    """
    details = details or {}
    final = str(details.get("final_decision") or "").strip()
    if final in _TERMINAL_ROUND2_STATUSES:
        return final

    display = str(details.get("round_status") or "").strip()
    top_level = str((existing_round or {}).get("round_status") or "").strip()
    if top_level in _TERMINAL_ROUND2_STATUSES and display not in _TERMINAL_ROUND2_STATUSES:
        return top_level
    return display or top_level or "Pending"


def _effective_round2_details(
    existing_round: dict | None, details: dict | None
) -> dict:
    """Projects stored Round 2 details onto the final decision.

    The stored object is kept as audit data; this copy only fixes the fields
    candidate-facing endpoints read. It never writes to the database.
    """
    projected = dict(details or {})
    status = _effective_round2_status(existing_round, projected)
    was_passed = projected.get("passed") is True
    projected["round_status"] = status

    if status == "Passed":
        projected["passed"] = True
        projected["review_needed"] = False
        projected["in_progress"] = False
        projected["session_locked"] = True
        projected["db_round_status"] = "Passed"
        if not projected.get("final_decision"):
            projected["final_decision"] = "Passed"
        if not was_passed or not projected.get("decision_label"):
            projected["decision_label"] = "Passed (Recruiter Review)"
    elif status == "Failed":
        projected["passed"] = False
        projected["review_needed"] = False
        projected["in_progress"] = False
        projected["session_locked"] = True
        projected["db_round_status"] = "Failed"
        if not projected.get("final_decision"):
            projected["final_decision"] = "Failed"
        if not projected.get("decision_label"):
            projected["decision_label"] = "Failed (Final)"
    elif status == "Under Review":
        projected["passed"] = False
        projected["review_needed"] = True
        # The attempt was submitted; it is waiting on a recruiter, not still
        # being answered. Keeping in_progress=True made the UI show a live
        # assessment after submission.
        projected["in_progress"] = False
        projected["session_locked"] = True

    return projected


def get_quiz_status_for_application(application_id: str, candidate_user: dict) -> dict:
    application = fetch_application(application_id)
    if not _is_owner(application, candidate_user):
        raise HTTPException(status_code=403, detail="You cannot access Round 2 status for this application.")

    status = application.get("decision_status")
    if status != "Shortlisted":
        return {
            "application_id": application_id,
            "decision_status": status,
            "generation_status": "locked",
            "is_ready": False,
        }

    round_res = (
        get_supabase()
        .table("application_rounds")
        .select("*")
        .eq("application_id", application_id)
        .eq("round_number", 2)
        .execute()
    )
    existing_round = round_res.data[0] if round_res.data else None
    details = (existing_round.get("details") or {}) if existing_round else {}

    has_questions = bool(details.get("questions") and details.get("solutions"))
    gen_status = details.get("generation_status") or ("ready" if has_questions else "not_started")
    is_completed = _round_completed(existing_round, details)

    # A cached package can predate the gate guarantees. It may only be reported
    # ready while the attempt is still pristine; started/completed attempts are
    # historical and must never be rewritten.
    if (
        has_questions
        and not is_completed
        and not details.get("assessment_started_at")
    ):
        evidence_problem = _package_gate_evidence_problem(details)
        if evidence_problem:
            details = _invalidate_unevidenced_cached_package(details)
            details = _store_generation_failure(
                application_id,
                existing_round,
                details,
                evidence_problem,
                retryable=True,
            )
            has_questions = False
            gen_status = "generation_failed"

    # Enqueue only when nothing is already in flight. Polling this endpoint
    # every few seconds used to reset "generating" back to "queued" and push
    # the same application into the generation queue again and again.
    if not has_questions and not is_completed and gen_status not in ("queued", "generating"):
        if gen_status == "runner_unavailable":
            runner = code_execution_status()
            if not runner.get("available"):
                details = _runner_unavailable_details(
                    details, str(runner.get("reason") or RUNNER_UNAVAILABLE_MESSAGE)
                )
            elif enqueue_assessment_generation(application_id):
                gen_status = "queued"
        elif gen_status == "generation_failed":
            # Retry a fail-closed generation only after a cooldown so polling
            # cannot hammer the model provider.
            if details.get("generation_retryable") and _generation_retry_due(details):
                if enqueue_assessment_generation(application_id):
                    gen_status = "queued"
        else:
            enqueue_assessment_generation(application_id)
            gen_status = "queued"

    round_status = _effective_round2_status(existing_round, details)
    if round_status == "In Progress" and is_completed:
        round_status = "Under Review"

    return {
        "application_id": application_id,
        "round_number": 2,
        "round_status": round_status,
        "generation_status": gen_status,
        "generation_error": details.get("generation_error"),
        "generation_retryable": bool(details.get("generation_retryable")),
        "is_ready": (gen_status == "ready" and has_questions) or is_completed,
        "total_questions": len(details.get("questions") or []),
    }


# --------------------------------------------------------------------------
# Public Service Endpoints
# --------------------------------------------------------------------------

def _round_completed(existing_round: dict | None, details: dict | None) -> bool:
    details = details or {}
    return bool(
        existing_round
        and (
            existing_round.get("completed_at")
            or details.get("completed_at")
            or existing_round.get("score") is not None
            or existing_round.get("round_status") in ("Passed", "Failed", "Under Review")
        )
    )


def start_quiz_for_application(application_id: str, candidate_user: dict) -> dict:
    """Starts the 60-minute clock only when the candidate explicitly begins.

    Loading the precheck page must never consume assessment time. The endpoint
    is idempotent so a refresh resumes the existing clock instead of resetting
    it.
    """
    application = fetch_application(application_id)
    if not _is_owner(application, candidate_user):
        raise HTTPException(status_code=403, detail="You cannot start Round 2 for this application.")

    status = application.get("decision_status")
    if status != "Shortlisted":
        raise HTTPException(
            status_code=400,
            detail=f"This application is currently '{status}'. Round 2 is only unlocked after a recruiter shortlists your profile.",
        )

    round_res = (
        get_supabase()
        .table("application_rounds")
        .select("*")
        .eq("application_id", application_id)
        .eq("round_number", 2)
        .execute()
    )
    existing_round = round_res.data[0] if round_res.data else None
    if not existing_round:
        raise HTTPException(status_code=409, detail="Round 2 has not been unlocked for this application yet.")

    details = existing_round.get("details") or {}
    package_id = (
        _ensure_package_id(details)
        if details.get("questions") and details.get("solutions")
        else str(details.get("package_id") or "")
    )
    timing = _assessment_timing(details, existing_round)
    if _round_completed(existing_round, details):
        return {
            "application_id": application_id,
            "round_number": 2,
            "round_status": _effective_round2_status(existing_round, details),
            "is_started": True,
            "is_completed": True,
            "resumed": True,
            "package_id": package_id,
            **timing,
        }

    if not (details.get("questions") and details.get("solutions")):
        raise HTTPException(
            status_code=409,
            detail="The assessment is still being prepared. Try again in a few seconds.",
        )

    if timing["is_started"]:
        return {
            "application_id": application_id,
            "round_number": 2,
            "round_status": "In Progress",
            "is_completed": False,
            "resumed": True,
            "package_id": package_id,
            **timing,
        }

    # The candidate must not be able to consume their 60-minute window on a
    # package the quality gate cannot vouch for. The status/GET endpoints
    # archive it and make the retry build a fresh package.
    if _package_gate_evidence_problem(details):
        raise HTTPException(
            status_code=409,
            detail=(
                "This assessment package failed quality verification and was "
                "not served. Reload the assessment to retry generation."
            ),
        )

    if _invitation_expired(details):
        raise HTTPException(
            status_code=403,
            detail="The 24-hour invitation window to begin this assessment has expired. Contact your recruiter for a new invitation.",
        )

    # Starting a coding assessment without a runner would consume the
    # candidate's 60-minute window on a section that cannot be submitted.
    if any(q.get("type") == "coding" for q in (details.get("questions") or [])):
        try:
            ensure_code_execution_available()
        except CodeExecutionDisabled as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    now = datetime.now(timezone.utc)
    started_at = now.isoformat()
    assessment_expires_at = (now + timedelta(minutes=TIME_LIMIT_MINUTES)).isoformat()
    details = dict(details)
    details["assessment_started_at"] = started_at
    details["assessment_expires_at"] = assessment_expires_at
    details["in_progress"] = True
    details["session_locked"] = True

    get_supabase().table("application_rounds").update(
        {
            "details": details,
            "started_at": started_at,
            "round_status": "In Progress",
        }
    ).eq("application_id", application_id).eq("round_number", 2).execute()

    return {
        "application_id": application_id,
        "round_number": 2,
        "round_status": "In Progress",
        "is_started": True,
        "is_completed": False,
        "resumed": False,
        "package_id": package_id,
        "assessment_started_at": started_at,
        "assessment_expires_at": assessment_expires_at,
        "remaining_seconds": TIME_LIMIT_MINUTES * 60,
        "grace_seconds": ASSESSMENT_GRACE_SECONDS,
        "grace_seconds_remaining": 0,
        "is_expired": False,
        "time_limit_minutes": TIME_LIMIT_MINUTES,
    }


def get_quiz_for_application(application_id: str, candidate_user: dict) -> dict:
    application = fetch_application(application_id)
    if not _is_owner(application, candidate_user):
        raise HTTPException(status_code=403, detail="You cannot access Round 2 for this application.")

    status = application.get("decision_status")
    if status != "Shortlisted":
        raise HTTPException(
            status_code=400,
            detail=f"This application is currently '{status}'. Round 2 is only unlocked after a recruiter shortlists your profile."
        )

    role = None
    try:
        role = fetch_role(application["job_role_id"])
    except Exception:
        role = {}

    # Check if currently queued or generating
    round_res = (
        get_supabase()
        .table("application_rounds")
        .select("*")
        .eq("application_id", application_id)
        .eq("round_number", 2)
        .execute()
    )
    existing_round = round_res.data[0] if round_res.data else None
    existing_details = (existing_round.get("details") or {}) if existing_round else {}

    expires_at = existing_details.get("expires_at")
    timing = _assessment_timing(existing_details, existing_round)
    invitation_expired = _invitation_expired(existing_details)
    is_expired = bool(timing["is_expired"] or invitation_expired)

    gen_status = existing_details.get("generation_status")
    has_questions = bool(existing_details.get("questions") and existing_details.get("solutions"))

    # A fail-closed package may be retried after a cooldown. Until then the
    # candidate sees the recorded error instead of an unapproved package.
    if not has_questions and gen_status == "generation_failed":
        if existing_details.get("generation_retryable") and _generation_retry_due(
            existing_details
        ):
            if enqueue_assessment_generation(application_id, role):
                gen_status = "queued"

    # The background worker owns generation. Starting a second on-demand build
    # here used to race the worker and replace the package that was about to be
    # served, which is how a candidate ended up answering a package the scorer
    # no longer had.
    if not has_questions and gen_status in ("queued", "generating", "generation_failed"):
        return {
            "application_id": application_id,
            "round_number": 2,
            "round_type": "Technical Quiz",
            "round_status": existing_round.get("round_status", "Pending") if existing_round else "Pending",
            "generation_status": gen_status,
            "generation_error": existing_details.get("generation_error"),
            "generation_retryable": bool(existing_details.get("generation_retryable")),
            "is_ready": False,
            "is_completed": False,
            "is_expired": is_expired,
            "invitation_expired": invitation_expired,
            "expires_at": expires_at,
            **timing,
            "questions": [],
            "role_title": (role or {}).get("title") or "Technical Engineer",
            "time_limit_minutes": TIME_LIMIT_MINUTES,
            "threshold_score": PASS_THRESHOLD_SCORE,
            "total_questions": 20,
            "details": _candidate_safe_quiz_details(existing_details),
        }

    # If round is already submitted/finalized, lock package and return completed state without regeneration
    is_already_completed = _round_completed(existing_round, existing_details)
    if is_already_completed:
        effective_details = _effective_round2_details(existing_round, existing_details)
        return {
            "application_id": application_id,
            "round_number": 2,
            "round_type": "Technical Quiz",
            "round_status": effective_details["round_status"],
            "passed": effective_details.get("passed", False),
            "review_needed": effective_details.get("review_needed", False),
            "in_progress": effective_details.get("in_progress", False),
            "decision_label": effective_details.get("decision_label", "Finalized"),
            "generation_status": "ready",
            "is_ready": True,
            "is_completed": True,
            "is_started": True,
            "completed_at": existing_round.get("completed_at") or existing_details.get("completed_at"),
            "score": existing_round.get("score"),
            "is_expired": False,
            "invitation_expired": False,
            "expires_at": expires_at,
            "package_id": _ensure_package_id(existing_details),
            "assessment_started_at": existing_details.get("assessment_started_at"),
            "assessment_expires_at": existing_details.get("assessment_expires_at"),
            "remaining_seconds": 0,
            "grace_seconds": ASSESSMENT_GRACE_SECONDS,
            "grace_seconds_remaining": 0,
            "questions": _candidate_safe_questions(existing_details.get("questions")),
            "role_title": (role or {}).get("title") or "Technical Engineer",
            "time_limit_minutes": TIME_LIMIT_MINUTES,
            "threshold_score": PASS_THRESHOLD_SCORE,
            "total_questions": len(existing_details.get("questions") or []),
            "details": _candidate_safe_quiz_details(effective_details),
        }

    # Never serve a cached, not-started package unless it can prove every MCQ
    # passed the gate at its served tier. Fail closed and archive the stale
    # package so the retry builds a fresh one instead of serving it again.
    if has_questions and not timing["is_started"]:
        evidence_problem = _package_gate_evidence_problem(existing_details)
        if evidence_problem:
            logger.warning(
                "[QUIZ] Refusing cached package for app %s: %s",
                application_id,
                evidence_problem,
            )
            updated = _invalidate_unevidenced_cached_package(existing_details)
            updated = _store_generation_failure(
                application_id,
                existing_round,
                updated,
                evidence_problem,
                retryable=True,
            )
            return {
                "application_id": application_id,
                "round_number": 2,
                "round_type": "Technical Quiz",
                "round_status": existing_round.get("round_status", "Pending") if existing_round else "Pending",
                "generation_status": "generation_failed",
                "generation_error": updated.get("generation_error"),
                "generation_retryable": True,
                "is_ready": False,
                "is_completed": False,
                "is_expired": is_expired,
                "invitation_expired": invitation_expired,
                "expires_at": expires_at,
                **timing,
                "questions": [],
                "role_title": (role or {}).get("title") or "Technical Engineer",
                "time_limit_minutes": TIME_LIMIT_MINUTES,
                "threshold_score": PASS_THRESHOLD_SCORE,
                "total_questions": 20,
                "details": _candidate_safe_quiz_details(updated),
            }

    if not has_questions:
        logger.info("[QUIZ] Missing complete questions/solutions for app %s. Building package now...", application_id)
        try:
            # Do not force a refresh here. Two tabs (or a retried request) can
            # both observe an empty round; the per-application lock serializes
            # them, and the second call must reuse the package the first just
            # built instead of replacing it under the candidate.
            pkg = _build_or_load_assessment_package(application, role)
            has_questions = True
        except AssessmentGenerationError as build_exc:
            logger.warning(
                "[QUIZ] On-demand package build failed closed for app %s: %s",
                application_id,
                build_exc,
            )
            updated = _store_generation_failure(
                application_id,
                existing_round,
                existing_details,
                str(build_exc),
                retryable=getattr(build_exc, "retryable", True),
            )
            return {
                "application_id": application_id,
                "round_number": 2,
                "round_type": "Technical Quiz",
                "round_status": existing_round.get("round_status", "Pending") if existing_round else "Pending",
                "generation_status": "generation_failed",
                "generation_error": updated.get("generation_error"),
                "generation_retryable": True,
                "is_ready": False,
                "is_completed": False,
                "is_expired": is_expired,
                "invitation_expired": invitation_expired,
                "expires_at": expires_at,
                **timing,
                "questions": [],
                "role_title": (role or {}).get("title") or "Technical Engineer",
                "time_limit_minutes": TIME_LIMIT_MINUTES,
                "threshold_score": PASS_THRESHOLD_SCORE,
                "total_questions": 20,
                "details": _candidate_safe_quiz_details(updated),
            }
        except CodeExecutionDisabled as build_exc:
            logger.warning(
                "[QUIZ] On-demand package build blocked for app %s: %s",
                application_id,
                build_exc,
            )
            _store_runner_unavailable(
                application_id, existing_round, existing_details, str(build_exc)
            )
            gen_status = "runner_unavailable"
            return {
                "application_id": application_id,
                "round_number": 2,
                "round_type": "Technical Quiz",
                "round_status": existing_round.get("round_status", "Pending") if existing_round else "Pending",
                "generation_status": gen_status,
                "generation_error": str(build_exc)[:500],
                "generation_retryable": True,
                "is_ready": False,
                "is_completed": False,
                "is_expired": is_expired,
                "invitation_expired": invitation_expired,
                "expires_at": expires_at,
                **timing,
                "questions": [],
                "role_title": (role or {}).get("title") or "Technical Engineer",
                "time_limit_minutes": TIME_LIMIT_MINUTES,
                "threshold_score": PASS_THRESHOLD_SCORE,
                "total_questions": 20,
                "details": _candidate_safe_quiz_details(existing_details),
            }
        except Exception as build_exc:
            logger.warning("[QUIZ] On-demand package build error for app %s: %s", application_id, build_exc)
            if gen_status not in ("queued", "generating"):
                enqueue_assessment_generation(application_id, role)
                gen_status = "generating"
            return {
                "application_id": application_id,
                "round_number": 2,
                "round_type": "Technical Quiz",
                "round_status": existing_round.get("round_status", "Pending") if existing_round else "Pending",
                "generation_status": gen_status,
                "is_ready": False,
                "is_completed": False,
                "is_expired": is_expired,
                "invitation_expired": invitation_expired,
                "expires_at": expires_at,
                **timing,
                "questions": [],
                "role_title": (role or {}).get("title") or "Technical Engineer",
                "time_limit_minutes": TIME_LIMIT_MINUTES,
                "threshold_score": PASS_THRESHOLD_SCORE,
                "total_questions": 20,
                "details": _candidate_safe_quiz_details(existing_details),
            }

    if "pkg" not in locals():
        pkg = _build_or_load_assessment_package(application, role)
    round_data = pkg["round"]
    details = _effective_round2_details(round_data, round_data.get("details") or {})
    round_status = details["round_status"]
    timing = _assessment_timing(details, round_data)
    invitation_expired = _invitation_expired(details)
    is_expired = bool(timing["is_expired"] or invitation_expired)

    # The 60-minute clock is created only by start_quiz_for_application. GET is
    # intentionally read-only so loading the precheck never consumes time.
    assessment_expires_at = details.get("assessment_expires_at")

    # Public questions only. Correct indices, explanations, and hidden tests
    # stay server-side until the attempt is completed.
    questions = _candidate_safe_questions(pkg["questions"])

    return {
        "application_id": application_id,
        "round_number": 2,
        "round_type": "Technical Quiz",
        "round_status": round_status,
        "generation_status": "ready",
        "is_ready": True,
        "is_completed": False,
        "is_expired": is_expired,
        "invitation_expired": invitation_expired,
        "package_id": _ensure_package_id(details),
        "expires_at": expires_at or details.get("expires_at"),
        "assessment_started_at": details.get("assessment_started_at"),
        "assessment_expires_at": assessment_expires_at,
        "remaining_seconds": timing["remaining_seconds"],
        "grace_seconds": ASSESSMENT_GRACE_SECONDS,
        "grace_seconds_remaining": timing["grace_seconds_remaining"],
        "is_started": timing["is_started"],
        "score": round_data.get("score"),
        "pass_mark": PASS_THRESHOLD_SCORE,
        "role_title": (role or {}).get("title") or "Technical Engineer",
        "completed_at": round_data.get("completed_at"),
        "time_limit_minutes": pkg["time_limit_minutes"],
        "threshold_score": pkg["threshold_score"],
        "total_questions": len(questions),
        "details": _candidate_safe_quiz_details(details),
        "questions": questions,
    }


def run_code_for_question(
    application_id: str,
    candidate_user: dict,
    question_id: str,
    language: str,
    code: str,
    package_id: str | None = None,
) -> dict:
    """Executes candidate code against public sample test cases in Python, JS, Java, C++, or C."""
    application = fetch_application(application_id)
    if not _is_owner(application, candidate_user):
        raise HTTPException(status_code=403, detail="You cannot run code for this application.")

    # Guard against code execution after round finalization
    round_res = (
        get_supabase()
        .table("application_rounds")
        .select("round_status, completed_at, score, details")
        .eq("application_id", application_id)
        .eq("round_number", 2)
        .execute()
    )
    existing_round = None
    existing_details: dict = {}
    if round_res.data:
        existing_round = round_res.data[0]
        existing_details = existing_round.get("details") or {}
        if (
            existing_round.get("completed_at")
            or existing_round.get("score") is not None
            or existing_round.get("round_status") in ("Passed", "Failed", "Under Review")
        ):
            raise HTTPException(status_code=409, detail="Assessment has already been completed and submitted.")

    role = None
    try:
        role = fetch_role(application["job_role_id"])
    except Exception:
        role = {}

    pkg, pkg_details, _ = _resolve_package_snapshot(
        application, role, existing_round, existing_details, package_id
    )
    pkg_round = pkg.get("round") or {}
    timing = _assessment_timing(pkg_details, pkg_round)
    if not timing["is_started"]:
        raise HTTPException(
            status_code=409,
            detail="Begin the assessment before running code.",
        )
    if timing["is_expired"]:
        raise HTTPException(
            status_code=403,
            detail="The 60-minute assessment window has expired.",
        )

    solutions = pkg["solutions"]
    sol = solutions.get(question_id)

    if not sol or sol.get("type") != "coding":
        raise HTTPException(status_code=404, detail="Coding problem not found.")

    test_cases = sol.get("test_cases") or []
    # Candidate code preview runs only public sample test cases to preserve test integrity
    public_tests = [tc for tc in test_cases if not tc.get("hidden")]
    if not public_tests:
        public_tests = test_cases[:2]  # First two are standard public examples
    question = next(
        (
            item
            for item in (pkg.get("questions") or [])
            if isinstance(item, dict) and item.get("id") == question_id
        ),
        {},
    )
    coding_signature = sol.get("signature") or infer_coding_signature(question)
    try:
        return execute_code_submission(
            language, code, public_tests, signature=coding_signature
        )
    except CodeExecutionDisabled as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def submit_quiz_for_application(
    application_id: str,
    candidate_user: dict,
    answers: dict,
    proctoring_log: dict | None = None,
    package_id: str | None = None,
) -> dict:
    application = fetch_application(application_id)
    if not _is_owner(application, candidate_user):
        raise HTTPException(status_code=403, detail="You cannot submit Round 2 for this application.")

    # Idempotent check: if Round 2 was already submitted and finalized, return existing score package
    round_res = (
        get_supabase()
        .table("application_rounds")
        .select("round_status,score,details,completed_at")
        .eq("application_id", application_id)
        .eq("round_number", 2)
        .execute()
    )
    existing_round = round_res.data[0] if round_res.data else None
    # A completed round is terminal even when the review band stored
    # round_status='In Progress' (legacy schema constraint). Never allow a
    # candidate to resubmit after seeing the locked package/solutions.
    if existing_round and (
        existing_round.get("completed_at")
        or existing_round.get("score") is not None
        or existing_round.get("round_status") in ("Passed", "Failed", "Under Review")
    ):
        existing_details = existing_round.get("details") or {}
        effective_details = _effective_round2_details(existing_round, existing_details)
        return {
            "application_id": application_id,
            "passed": effective_details.get("passed", False),
            "round_status": effective_details["round_status"],
            "review_needed": effective_details.get("review_needed", False),
            "in_progress": effective_details.get("in_progress", False),
            "decision_label": effective_details.get("decision_label", "Finalized"),
            "criteria_tags": existing_details.get("criteria_tags", []),
            "score": existing_round.get("score"),
            "pass_mark": PASS_THRESHOLD_SCORE,
            "review_threshold": REVIEW_THRESHOLD_SCORE,
            "earned_points": existing_details.get("earned_points", 0),
            "total_points": existing_details.get("total_points", 100),
            "message": "Assessment was already submitted and scored.",
            "details": _candidate_safe_quiz_details(effective_details),
        }

    status = application.get("decision_status")
    if status != "Shortlisted":
        raise HTTPException(
            status_code=400,
            detail=f"This application is '{status}'. Round 2 is only open to Shortlisted candidates."
        )

    role = None
    try:
        role = fetch_role(application["job_role_id"])
    except Exception:
        role = {}

    existing_details = (existing_round.get("details") or {}) if existing_round else {}
    pkg, pkg_details, scored_from_history = _resolve_package_snapshot(
        application, role, existing_round, existing_details, package_id
    )
    pkg_round = pkg.get("round") or {}
    timing = _assessment_timing(pkg_details, pkg_round)
    if not timing["is_started"] and _invitation_expired(pkg_details):
        raise HTTPException(
            status_code=403,
            detail="The 24-hour window to complete this assessment has expired.",
        )
    if not timing["is_started"]:
        # Loading the quiz must not create a scoreable attempt. The clock is
        # created only by start_quiz_for_application, so a submit that never
        # started has no server deadline to enforce and must be rejected.
        raise HTTPException(
            status_code=409,
            detail="Start the assessment before submitting it.",
        )
    if timing["is_expired"]:
        raise HTTPException(
            status_code=403,
            detail="The 60-minute assessment window has expired.",
        )

    solutions = pkg["solutions"]
    questions = pkg["questions"]

    if any(q.get("type") == "coding" for q in questions):
        try:
            ensure_code_execution_available()
        except CodeExecutionDisabled as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    total_points = 0.0
    earned_points = 0.0
    breakdown = []

    raw_answers = answers if isinstance(answers, dict) else {}
    mcq_section = raw_answers.get("mcq")
    coding_section = raw_answers.get("coding")
    # The client may send a flat {question_id: answer} map or a nested
    # {"mcq": {...}, "coding": {...}} object. Anything else is ignored
    # instead of raising AttributeError on .get().
    if "mcq" in raw_answers:
        mcq_answers = mcq_section if isinstance(mcq_section, dict) else {}
    else:
        mcq_answers = raw_answers
    coding_answers = coding_section if isinstance(coding_section, dict) else {}

    for q in questions:
        q_id = q.get("id")
        if not q_id:
            continue
        q_type = q.get("type")
        try:
            q_pts = float(q.get("points", 2))
        except (TypeError, ValueError):
            q_pts = 2.0
        total_points += q_pts
        sol = solutions.get(q_id) or {}

        if q_type == "mcq":
            user_ans = mcq_answers.get(q_id)
            correct_idx = sol.get("correct_index")
            is_correct = False
            if user_ans is not None and correct_idx is not None:
                try:
                    is_correct = int(user_ans) == int(correct_idx)
                except (ValueError, TypeError):
                    pass
                if not is_correct and isinstance(user_ans, str) and q.get("options"):
                    opts = q.get("options", [])
                    try:
                        c_idx = int(correct_idx)
                        if 0 <= c_idx < len(opts):
                            is_correct = user_ans.strip().lower() == str(opts[c_idx]).strip().lower()
                    except Exception:
                        pass

            pts_awarded = q_pts if is_correct else 0.0
            earned_points += pts_awarded

            breakdown.append({
                "id": q_id,
                "index": q.get("index"),
                "type": "mcq",
                "difficulty": q.get("difficulty"),
                "points_possible": q_pts,
                "points_earned": pts_awarded,
                "is_correct": is_correct,
                "selected_index": user_ans,
                "correct_index": correct_idx,
                "explanation": sol.get("explanation"),
                "topic": q.get("topic"),
            })

        elif q_type == "coding":
            # Coding answers are candidate-controlled JSON: a string, a list or
            # a null must be treated as an empty submission, not crash scoring.
            code_submission = coding_answers.get(q_id)
            if not isinstance(code_submission, dict):
                code_submission = {}
            submitted_code = code_submission.get("code")
            if not isinstance(submitted_code, str):
                submitted_code = ""
            submitted_lang = str(code_submission.get("language") or "javascript")

            public_cases = sol.get("test_cases") or []
            hidden_cases = sol.get("hidden_test_cases") or []
            all_cases = public_cases + hidden_cases

            if submitted_code and submitted_code.strip():
                # Server-side execution across ALL test cases (Public + Hidden)
                # Eliminates hardcoded if-condition bypasses
                coding_signature = sol.get("signature") or infer_coding_signature(q)
                exec_result = execute_code_submission(
                    submitted_lang,
                    submitted_code,
                    all_cases,
                    signature=coding_signature,
                )
                total_tests = len(all_cases)
                tests_passed = exec_result.get("passed_count", 0)
                all_results = exec_result.get("results", [])

                public_results = all_results[:len(public_cases)]
                hidden_results = all_results[len(public_cases):]
                public_passed = sum(1 for r in public_results if r.get("passed"))
                hidden_passed = sum(1 for r in hidden_results if r.get("passed"))

                return_type = str((coding_signature or {}).get("return_type") or "int")
                positive_indices = [
                    index
                    for index, case in enumerate(all_cases)
                    if not coding_expected_is_default(case.get("expected"), return_type)
                ]
                positive_total = len(positive_indices)
                positive_passed = sum(
                    1
                    for index in positive_indices
                    if index < len(all_results) and all_results[index].get("passed")
                )
            else:
                total_tests = len(all_cases) or 1
                tests_passed = 0
                public_passed = 0
                hidden_passed = 0
                public_results = []
                hidden_results = []
                positive_total = 0
                positive_passed = 0

            # Passing only empty/zero/false cases proves nothing: the starter
            # (or a one-line no-op) already satisfies them. Credit requires at
            # least one positive, non-default case to pass. A correct solution
            # still passes every case and receives the full ratio.
            credit_suppressed = positive_total == 0 or positive_passed == 0
            ratio = (
                0.0
                if credit_suppressed
                else min(1.0, max(0.0, tests_passed / max(1, total_tests)))
            )
            pts_awarded = round(q_pts * ratio, 2)
            earned_points += pts_awarded
            negative_passed = max(0, tests_passed - positive_passed)
            is_correct = (
                tests_passed == total_tests
                and total_tests > 0
                and positive_total > 0
                and positive_passed == positive_total
            )

            breakdown.append({
                "id": q_id,
                "index": q.get("index"),
                "type": "coding",
                "title": q.get("title"),
                "difficulty": q.get("difficulty"),
                "points_possible": q_pts,
                "points_earned": pts_awarded,
                "tests_passed": tests_passed,
                "total_tests": total_tests,
                "positive_tests": positive_total,
                "positive_passed": positive_passed,
                "negative_tests_passed": negative_passed,
                "credit_suppressed": credit_suppressed,
                "public_passed": public_passed,
                "public_total": len(public_cases),
                "hidden_passed": hidden_passed,
                "hidden_total": len(hidden_cases),
                "is_correct": is_correct,
                "code_submitted": submitted_code,
                "language": submitted_lang,
                "topic": q.get("topic"),
                "public_results": public_results,
                "hidden_results_summary": [
                    {
                        "id": hr.get("id"),
                        "description": hr.get("description") or f"Secret Test #{idx+1}",
                        "passed": hr.get("passed", False),
                        "error": hr.get("error") if not hr.get("passed") else None,
                    }
                    for idx, hr in enumerate(hidden_results)
                ],
            })

    # Round 2 is tier-normalized: MCQ tiers weigh 20/35/45 (70% of the score)
    # and coding weighs 30%. Displayed points are the weighted 0-100 values so
    # "points earned" and the reported percentage can never disagree.
    final_score = compute_round2_weighted_score(breakdown)

    coding_items = [b for b in breakdown if b.get("type") == "coding"]
    total_coding_pts = sum(b.get("points_possible", 0.0) for b in coding_items)
    earned_coding_pts = sum(b.get("points_earned", 0.0) for b in coding_items)
    all_coding_passed = (
        len(coding_items) > 0
        and all(
            b.get("total_tests", 0) > 0
            and b.get("tests_passed", 0) == b.get("total_tests", 1)
            and b.get("positive_tests", 0) > 0
            and b.get("positive_passed", 0) == b.get("positive_tests", 0)
            for b in coding_items
        )
    )

    criteria_tags = []
    if all_coding_passed:
        criteria_tags.append("⭐ Perfect Coding Score (100% Tests Passed)")

    # Proctoring & Session Integrity Analysis
    proc = proctoring_log if isinstance(proctoring_log, dict) else {}
    tab_switches = _safe_int(proc.get("tab_switches"))
    paste_events = _safe_int(proc.get("paste_events"))
    fullscreen_exits = _safe_int(proc.get("fullscreen_exits"))
    webcam_proctored = bool(proc.get("webcam_proctored", False))
    phone_detected_count = _safe_int(proc.get("phone_detected_count"))
    multiple_persons_count = _safe_int(proc.get("multiple_persons_count"))
    face_missing_count = _safe_int(proc.get("face_missing_count"))

    # The submission body is candidate-controlled. Server-recorded events are
    # authoritative, so keep the stricter of the two counts for every signal.
    stored_integrity = _stored_round2_integrity(application_id)
    if stored_integrity:
        tab_switches = max(tab_switches, stored_integrity.get("tab_switches", 0))
        paste_events = max(paste_events, stored_integrity.get("paste_events", 0))
        fullscreen_exits = max(fullscreen_exits, stored_integrity.get("fullscreen_exits", 0))
        phone_detected_count = max(
            phone_detected_count, stored_integrity.get("phone_detected_count", 0)
        )
        multiple_persons_count = max(
            multiple_persons_count, stored_integrity.get("multiple_persons_count", 0)
        )
        face_missing_count = max(
            face_missing_count, stored_integrity.get("face_missing_count", 0)
        )
        webcam_proctored = True

    if phone_detected_count > 0:
        integrity_status = f"Flagged (Mobile Phone Detected - {phone_detected_count}x)"
        integrity_badge = "bad"
        integrity_flag = True
        criteria_tags.append(f"🚨 Proctoring Alert: Mobile Phone Detected ({phone_detected_count}x)")
    elif multiple_persons_count > 0:
        integrity_status = f"Flagged (Multiple Persons Detected - {multiple_persons_count}x)"
        integrity_badge = "bad"
        integrity_flag = True
        criteria_tags.append(f"🚨 Proctoring Alert: Multiple Persons in Frame ({multiple_persons_count}x)")
    elif tab_switches >= 3:
        integrity_status = "Flagged (Excessive Tab Switching)"
        integrity_badge = "bad"
        integrity_flag = True
        criteria_tags.append(f"⚠️ Proctoring Alert: {tab_switches} Tab Switches Detected")
    elif face_missing_count >= 3:
        integrity_status = f"Review Recommended (Candidate Left Camera {face_missing_count}x)"
        integrity_badge = "warn"
        integrity_flag = False
        criteria_tags.append(f"⚠️ Proctoring Note: Candidate left camera view ({face_missing_count}x)")
    elif tab_switches > 0 or paste_events > 3:
        integrity_status = "Review Recommended"
        integrity_badge = "warn"
        integrity_flag = False
        criteria_tags.append(f"⚠️ Proctoring Note: {tab_switches} Tab Switch(es) Recorded")
    else:
        cam_desc = "Webcam Monitored & Verified" if webcam_proctored else "Clean Focus Session"
        integrity_status = "Verified Clean"
        integrity_badge = "good"
        integrity_flag = False
        criteria_tags.append(f"🛡️ {cam_desc} (0 Device / Focus Flags)")

    proctoring_summary = {
        "integrity_status": integrity_status,
        "integrity_badge": integrity_badge,
        "integrity_flag": integrity_flag,
        "tab_switches": tab_switches,
        "paste_events": paste_events,
        "fullscreen_exits": fullscreen_exits,
        "webcam_proctored": webcam_proctored,
        "phone_detected_count": phone_detected_count,
        "multiple_persons_count": multiple_persons_count,
        "face_missing_count": face_missing_count,
        "switch_timestamps": proc.get("switch_timestamps", []),
        "paste_log": proc.get("paste_log", []),
        "webcam_events": proc.get("webcam_events", []),
    }

    ats_score = application.get("overall_score")
    if ats_score is not None:
        try:
            if float(ats_score) >= 80.0:
                criteria_tags.append(f"💼 High ATS Resume Alignment ({round(float(ats_score))}/100)")
        except (ValueError, TypeError):
            pass

    has_malpractice = bool(
        proctoring_summary.get("integrity_flag")
        or phone_detected_count > 0
        or multiple_persons_count > 0
        or face_missing_count > 3
        or tab_switches >= 3
    )

    if final_score >= PASS_THRESHOLD_SCORE and not has_malpractice:
        passed = True
        display_status = "Passed"
        db_round_status = "Passed"
        review_needed = False
        decision_label = "Auto-Qualified (80%+ with Clean Proctoring)"
    elif final_score >= PASS_THRESHOLD_SCORE and has_malpractice:
        passed = False
        display_status = "Under Review"
        db_round_status = "In Progress"
        review_needed = True
        decision_label = "Held for Recruiter Review (Score 80%+ but Integrity Flags Detected)"
        criteria_tags.append("⚠️ Proctoring Alert: Integrity flag/device detected during assessment. Held for recruiter snapshot review.")
    elif final_score >= REVIEW_THRESHOLD_SCORE or all_coding_passed:
        passed = False
        display_status = "Under Review"
        db_round_status = "In Progress"  # Respects DB check constraint ('Pending', 'In Progress', 'Passed', 'Failed', 'Skipped')
        review_needed = True
        decision_label = "Recruiter Discretion Review (50-79%)"
        if not criteria_tags:
            criteria_tags.append("📊 Review Band Score (50-79%)")
    else:
        passed = False
        display_status = "Failed"
        db_round_status = "Failed"
        review_needed = False
        decision_label = "Disqualified (<50%)"
        criteria_tags.append("❌ Below 50% Threshold: Auto-Disqualified")

    now_str = _now()

    # Start from the locked package details so generation provenance
    # (source, fallback_records, model_used, counts, generated_at) and
    # session metadata survive submission instead of being overwritten.
    audit_details = dict(pkg_details or {})
    audit_details.update({
        "score": final_score,
        "earned_points": round(final_score, 2),
        "total_points": 100,
        "raw_points": {
            "earned": round(earned_points, 2),
            "total": round(total_points, 2),
        },
        "score_weights": round2_weight_config(),
        "pass_mark": PASS_THRESHOLD_SCORE,
        "review_threshold": REVIEW_THRESHOLD_SCORE,
        "passed": passed,
        "round_status": display_status,
        "db_round_status": db_round_status,
        "review_needed": review_needed,
        "in_progress": False,
        "session_locked": True,
        # Preserve the automatic decision as audit evidence. A recruiter
        # override later adds final_decision/finalized_* without erasing it.
        "auto_decision": display_status,
        "auto_passed": passed,
        "auto_review_needed": review_needed,
        "decision_label": decision_label,
        "criteria_tags": criteria_tags,
        "coding_stats": {
            "total_points": round(total_coding_pts, 2),
            "earned_points": round(earned_coding_pts, 2),
            "all_passed": all_coding_passed,
        },
        "proctoring": proctoring_summary,
        "completed_at": now_str,
        "breakdown": breakdown,
        "answers_submitted": raw_answers,
        # Preserve questions and solutions so package is permanently locked and questions remain auditable
        "questions": questions,
        "solutions": solutions,
        "generation_status": "ready",
        "categories": pkg_details.get("categories") or [],
        "package_version": pkg_details.get("package_version", 2),
        "submitted_package_id": str(package_id or ""),
        "scored_package_id": str(package_id or _ensure_package_id(pkg_details)),
        "scored_from_history": scored_from_history,
    })
    if scored_from_history:
        audit_details["package_id"] = str(package_id)
        for entry in existing_details.get("package_history") or []:
            if isinstance(entry, dict) and entry.get("package_id") == package_id:
                audit_details["generated_at"] = entry.get("generated_at") or audit_details.get("generated_at")
                break
    audit_details.setdefault("source", "fallback_pool")
    audit_details.setdefault("llm_mcq_count", 0)
    audit_details.setdefault("bank_mcq_count", 0)
    audit_details.setdefault("llm_coding_count", 0)
    audit_details.setdefault("bank_coding_count", 0)

    get_supabase().table("application_rounds").upsert(
        {
            "application_id": application_id,
            "round_number": 2,
            "round_type": "Technical Quiz",
            "round_status": db_round_status,
            "score": final_score,
            "pass_mark": PASS_THRESHOLD_SCORE,
            "completed_at": now_str,
            "details": audit_details,
        },
        on_conflict="application_id,round_number",
    ).execute()

    if passed:
        get_supabase().table("applications").update(
            {
                "current_stage": "Interview",
                "current_round_number": 3,
                "updated_at": now_str,
            }
        ).eq("id", application_id).execute()

        get_supabase().table("application_rounds").upsert(
            {
                "application_id": application_id,
                "round_number": 3,
                "round_type": "HR Interview",
                "round_status": "Pending",
                "pass_mark": ROUND3_PASS_MARK,
                "details": {
                    "note": f"Auto-qualified for Round 3 AI HR Interview with assessment score {final_score:g}%.",
                },
            },
            on_conflict="application_id,round_number",
        ).execute()

        try:
            from backend.services.email_service import send_round_outcome_email
            from backend.services.applications import _fetch_profile
            candidate_profile = _fetch_profile(application.get("candidate_id"))
            if candidate_profile and candidate_profile.get("email"):
                send_round_outcome_email(
                    candidate_email=candidate_profile["email"],
                    candidate_name=candidate_profile.get("full_name") or "Candidate",
                    role_title=(role or {}).get("title") or "Technical Role",
                    application_id=application_id,
                    round_number=2,
                    passed=True,
                )
        except Exception as mail_err:
            logger.warning("Could not dispatch Round 2 pass email: %s", mail_err)

    elif final_score < REVIEW_THRESHOLD_SCORE and not all_coding_passed:
        # Automatic Disqualification for scores below 50%
        get_supabase().table("applications").update(
            {
                "decision_status": "Rejected",
                "current_stage": "Closed",
                "updated_at": now_str,
            }
        ).eq("id", application_id).execute()

        get_supabase().table("application_events").insert(
            {
                "application_id": application_id,
                "actor_id": candidate_user["user_id"],
                "action": "auto_disqualified",
                "from_status": "Shortlisted",
                "to_status": "Rejected",
                "metadata": {
                    "score": final_score,
                    "threshold": REVIEW_THRESHOLD_SCORE,
                    "reason": f"Candidate scored {final_score:g}%, below 50% minimum passing mark. Automatically disqualified without recruiter intervention.",
                },
            }
        ).execute()

        try:
            from backend.services.email_service import send_round_outcome_email
            from backend.services.applications import _fetch_profile
            candidate_profile = _fetch_profile(application.get("candidate_id"))
            if candidate_profile and candidate_profile.get("email"):
                send_round_outcome_email(
                    candidate_email=candidate_profile["email"],
                    candidate_name=candidate_profile.get("full_name") or "Candidate",
                    role_title=(role or {}).get("title") or "Technical Role",
                    application_id=application_id,
                    round_number=2,
                    passed=False,
                    reason=f"Assessment score of {final_score:g}% was below the 50% minimum threshold.",
                )
        except Exception as mail_err:
            logger.warning("Could not dispatch Round 2 fail email: %s", mail_err)

    get_supabase().table("application_events").insert(
        {
            "application_id": application_id,
            "actor_id": candidate_user["user_id"],
            "action": "round_2_completed",
            "from_status": "Pending",
            "to_status": display_status,
            "metadata": {
                "score": final_score,
                "passed": passed,
                "round_status": display_status,
                "db_round_status": db_round_status,
                "review_needed": review_needed,
                "earned_points": round(final_score, 2),
                "total_points": 100,
                "raw_points": {
                    "earned": round(earned_points, 2),
                    "total": round(total_points, 2),
                },
                "threshold": PASS_THRESHOLD_SCORE,
                "criteria_tags": criteria_tags,
                "proctoring": proctoring_summary,
                "source": audit_details.get("source"),
                "llm_mcq_count": audit_details.get("llm_mcq_count"),
                "bank_mcq_count": audit_details.get("bank_mcq_count"),
                "llm_coding_count": audit_details.get("llm_coding_count"),
                "bank_coding_count": audit_details.get("bank_coding_count"),
            },
        }
    ).execute()

    invalidate_application_list_cache()

    if passed:
        message = (
            f"Congratulations! You scored {final_score:g}% (Threshold: {PASS_THRESHOLD_SCORE:g}%). "
            f"You have successfully qualified for Round 3 (AI HR Interview)!"
        )
    elif review_needed:
        message = (
            f"Assessment completed with a score of {final_score:g}%. "
            f"Your assessment and technical code submissions are currently under recruiter review for Round 3 shortlisting."
        )
    else:
        message = (
            f"Assessment completed with a score of {final_score:g}%. "
            f"The qualification threshold is {PASS_THRESHOLD_SCORE:g}%. Review your question breakdown below."
        )

    return {
        "application_id": application_id,
        "passed": passed,
        "round_status": display_status,
        "review_needed": review_needed,
        "decision_label": decision_label,
        "criteria_tags": criteria_tags,
        "score": final_score,
        "pass_mark": PASS_THRESHOLD_SCORE,
        "review_threshold": REVIEW_THRESHOLD_SCORE,
        "earned_points": round(final_score, 2),
        "total_points": 100,
        "message": message,
        "details": _candidate_safe_quiz_details(audit_details),
    }

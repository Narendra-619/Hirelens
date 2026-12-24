import hashlib
import json
import logging
import math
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
PREGENERATION_MAX_ATTEMPTS = 2
PREGENERATION_RETRY_DELAY_SECONDS = 0.5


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
    return _generation_retry_remaining_seconds(details) == 0


def _generation_retry_remaining_seconds(details: dict | None) -> int:
    details = details or {}
    failed_at = _parse_iso(details.get("generation_failed_at"))
    if failed_at is None:
        return 0
    elapsed = (datetime.now(timezone.utc) - failed_at).total_seconds()
    return max(0, int(math.ceil(GENERATION_RETRY_COOLDOWN_SECONDS - elapsed)))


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


def _stored_round2_integrity(
    application_id: str,
    started_at: str | None = None,
) -> dict[str, int]:
    """Reads the Round 2 telemetry the server already persisted for the active attempt."""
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
    if not isinstance(events, list) or not events:
        return {}

    cutoff = _parse_iso(started_at) or _parse_iso(details.get("assessment_started_at"))
    if cutoff is not None:
        filtered = []
        for ev in events:
            if not isinstance(ev, dict):
                continue
            ev_dt = _parse_iso(
                ev.get("timestamp") or ev.get("created_at") or ev.get("occurred_at")
            )
            if ev_dt is not None and ev_dt < cutoff:
                continue
            filtered.append(ev)
        events = filtered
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
                    {"id": 104, "description": "Deep valid path navigation", "input": ["/var/log/../log/syslog/../../etc"], "expected": "/var/etc"},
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
                "signature": {
                    "function_name": "solution",
                    "parameters": [
                        {"name": "query", "type": "list[int]"},
                        {"name": "candidates", "type": "list[str]"},
                        {"name": "k", "type": "int"},
                    ],
                    "return_type": "list[int]",
                },
                "description": (
                    "In vector search and semantic retrieval, candidate embeddings are scored against a query.\n\n"
                    "Given a 1D integer vector `query` (length D), an array of space-separated candidate embedding strings `candidates` (each encoding D integers), and an integer `k`:\n"
                    "1. Parse each candidate string into D integers and compute its dot product with `query`: sum(query[i] * candidate[i]).\n"
                    "2. Select the top `k` candidate indices with the highest dot products (break ties by smaller index), then return those indices sorted in ascending order.\n"
                    "3. If `k >= candidates.length`, return all indices `[0, 1, ..., candidates.length - 1]`."
                ),
                "constraints": [
                    "1 <= query.length <= 10^2",
                    "1 <= candidates.length <= 10^3",
                    "1 <= k <= 10^3",
                    "Each candidate string contains query.length space-separated integers"
                ],
                "examples": [
                    {"input": 'query = [1, 0], candidates = ["1 0", "0 1", "2 0"], k = 2', "output": "[0, 2]", "explanation": "Dot products: c0=1, c1=0, c2=2. Top 2 are indices 2 and 0; returned sorted by index: [0, 2]."},
                    {"input": 'query = [2, 3], candidates = ["1 1", "-1 -1"], k = 1', "output": "[0]", "explanation": "c0 = 2*1+3*1 = 5, c1 = 2*-1+3*-1 = -5. Top 1 is index [0]."}
                ],
                "starter_code": {
                    "javascript": "/**\n * @param {number[]} query\n * @param {string[]} candidates\n * @param {number} k\n * @return {number[]}\n */\nfunction solution(query, candidates, k) {\n    // Write your code here\n    return [];\n}",
                    "python": "def solution(query: list[int], candidates: list[str], k: int) -> list[int]:\n    \"\"\"\n    :type query: list[int]\n    :type candidates: list[str]\n    :type k: int\n    :rtype: list[int]\n    \"\"\"\n    # Write your code here\n    pass",
                    "java": "import java.util.*;\n\nclass Solution {\n    public int[] solution(int[] query, String[] candidates, int k) {\n        // Write your code here\n        return new int[0];\n    }\n}",
                    "cpp": "#include <vector>\n#include <string>\nusing namespace std;\n\nclass Solution {\npublic:\n    vector<int> solution(vector<int>& query, vector<string>& candidates, int k) {\n        // Write your code here\n        return {};\n    }\n};",
                    "c": "int* solution(int* query, int querySize, char** candidates, int candidatesSize, int k, int* returnSize) {\n    // Write your code here\n    *returnSize = 0;\n    return NULL;\n}"
                },
                "test_cases": [
                    {"id": 1, "description": "Top-2 selection across encoded vectors", "input": [[1, 0], ["1 0", "0 1", "2 0"], 2], "expected": [0, 2]},
                    {"id": 2, "description": "Single top match positive vs negative", "input": [[2, 3], ["1 1", "-1 -1"], 1], "expected": [0]},
                    {"id": 3, "description": "k equals candidates length returns all indices sorted", "input": [[1, 1], ["2 2", "3 3"], 2], "expected": [0, 1]}
                ],
                "hidden_test_cases": [
                    {"id": 101, "description": "k exceeds candidates count", "input": [[1, 1], ["2 2", "3 3"], 5], "expected": [0, 1]},
                    {"id": 102, "description": "Orthogonal zero dot products", "input": [[1, 0, 0], ["0 1 0", "0 0 1"], 1], "expected": [0]},
                    {"id": 103, "description": "Single element dimension", "input": [[5], ["-2", "10", "4"], 2], "expected": [1, 2]},
                    {"id": 104, "description": "Negative query vector", "input": [[-1, -1], ["1 1", "-2 -2", "0 0"], 1], "expected": [1]},
                    {"id": 105, "description": "Exact tie preserves lowest index tiebreaker", "input": [[1, 1], ["2 2", "2 2", "1 1"], 2], "expected": [0, 1]}
                ]
            },
            {
                "id": "code_2",
                "type": "coding",
                "difficulty": "medium",
                "points": 18,
                "topic": "Token Processing & Sliding Chunks",
                "title": "Token Context Window Chunk Serializer",
                "signature": {
                    "function_name": "solution",
                    "parameters": [
                        {"name": "tokens", "type": "list[int]"},
                        {"name": "chunk_size", "type": "int"},
                        {"name": "overlap", "type": "int"},
                    ],
                    "return_type": "list[str]",
                },
                "description": (
                    "In LLM inference and dataset preprocessing, long sequences of token IDs must be split into overlapping context windows.\n\n"
                    "Given an array of integer token IDs `tokens`, a maximum chunk size `chunk_size`, and an overlap count `overlap`:\n"
                    "1. Divide `tokens` into consecutive slices of up to `chunk_size` tokens.\n"
                    "2. Each subsequent chunk starts `chunk_size - overlap` positions after the previous chunk's start.\n"
                    "3. Stop once a chunk reaches or passes the end of `tokens`, formatting each chunk as space-separated token IDs (e.g. `\"1 2 3\"`).\n"
                    "4. If `tokens` is empty, return an empty array `[]`."
                ),
                "constraints": [
                    "0 <= tokens.length <= 10^4",
                    "1 <= chunk_size <= 10^3",
                    "0 <= overlap < chunk_size",
                    "tokens[i] are non-negative token IDs"
                ],
                "examples": [
                    {"input": "tokens = [1, 2, 3, 4, 5], chunk_size = 3, overlap = 1", "output": '["1 2 3", "3 4 5"]', "explanation": "Step is 3 - 1 = 2. Chunk 1: [1, 2, 3] (idx 0..2). Chunk 2: [3, 4, 5] (idx 2..4)."},
                    {"input": "tokens = [10, 20], chunk_size = 3, overlap = 1", "output": '["10 20"]', "explanation": "Length 2 < chunk_size 3; single chunk returned."}
                ],
                "starter_code": {
                    "javascript": "/**\n * @param {number[]} tokens\n * @param {number} chunk_size\n * @param {number} overlap\n * @return {string[]}\n */\nfunction solution(tokens, chunk_size, overlap) {\n    // Write your code here\n    return [];\n}",
                    "python": "def solution(tokens: list[int], chunk_size: int, overlap: int) -> list[str]:\n    \"\"\"\n    :type tokens: list[int]\n    :type chunk_size: int\n    :type overlap: int\n    :rtype: list[str]\n    \"\"\"\n    # Write your code here\n    pass",
                    "java": "import java.util.*;\n\nclass Solution {\n    public String[] solution(int[] tokens, int chunk_size, int overlap) {\n        // Write your code here\n        return new String[0];\n    }\n}",
                    "cpp": "#include <vector>\n#include <string>\nusing namespace std;\n\nclass Solution {\npublic:\n    vector<string> solution(vector<int>& tokens, int chunk_size, int overlap) {\n        // Write your code here\n        return {};\n    }\n};",
                    "c": "char** solution(int* tokens, int tokensSize, int chunk_size, int overlap, int* returnSize) {\n    // Write your code here\n    *returnSize = 0;\n    return NULL;\n}"
                },
                "test_cases": [
                    {"id": 1, "description": "Standard 5-token chunking with 1-token overlap", "input": [[1, 2, 3, 4, 5], 3, 1], "expected": ["1 2 3", "3 4 5"]},
                    {"id": 2, "description": "Tokens shorter than chunk size", "input": [[10, 20], 3, 1], "expected": ["10 20"]},
                    {"id": 3, "description": "Adjacent chunks with zero overlap", "input": [[1, 2, 3, 4], 2, 0], "expected": ["1 2", "3 4"]}
                ],
                "hidden_test_cases": [
                    {"id": 101, "description": "Empty tokens array boundary", "input": [[], 4, 2], "expected": []},
                    {"id": 102, "description": "Zero overlap strictly adjacent chunks", "input": [[1, 2, 3, 4], 2, 0], "expected": ["1 2", "3 4"]},
                    {"id": 103, "description": "Single element chunk size", "input": [[100, 200, 300], 1, 0], "expected": ["100", "200", "300"]},
                    {"id": 104, "description": "Partial trailing chunk", "input": [[1, 2, 3, 4, 5, 6, 7], 4, 2], "expected": ["1 2 3 4", "3 4 5 6", "5 6 7"]},
                    {"id": 105, "description": "Tokens exactly equal to chunk size", "input": [[5, 6, 7], 3, 1], "expected": ["5 6 7"]}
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


def _resolve_bank_domain(role_slug: str | None, role_title: str | None) -> str:
    return _resolve_coding_domain(role_title or role_slug)


def _raw_domain_mcq_pools(domain: str) -> tuple[list[dict], list[dict], list[dict]]:
    """Returns calibrated, pre-audited Easy, Medium, and Hard MCQ pools for a domain.

    Every item is self-contained, unambiguous, and tagged with its true
    cognitive tier (easy = single fact/flag/definition; medium = rule applied
    to a short scenario; hard = root-cause diagnosis from log/metric/config
    evidence or architectural failure trade-off within the 0-3 year band).
    """
    if domain == "Cloud & DevOps":
        easy_mcqs = [
            {"id": "e_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Git Branching",
             "question": "Which Git command creates and immediately switches to a new local branch named 'feature-deploy'?",
             "options": ["git checkout -b feature-deploy", "git branch -m feature-deploy", "git switch --delete feature-deploy", "git merge feature-deploy"],
             "correct_index": 0, "explanation": "'git checkout -b <branch>' or 'git switch -c <branch>' creates and switches to a new local branch."},
            {"id": "e_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Linux Processes",
             "question": "In a Linux server terminal, which command displays all actively running processes along with PID and memory consumption?",
             "options": ["ps aux", "cat /etc/hosts", "chmod +x", "ping localhost"],
             "correct_index": 0, "explanation": "'ps aux' lists all active system processes alongside PIDs, CPU, and memory usage."},
            {"id": "e_3", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Docker CLI",
             "question": "Which Docker CLI command displays only currently running containers on the host?",
             "options": ["docker ps", "docker images", "docker volume ls", "docker build ."],
             "correct_index": 0, "explanation": "'docker ps' lists only running containers, whereas 'docker ps -a' includes stopped containers."},
            {"id": "e_4", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "HTTP Gateway Errors",
             "question": "What does an HTTP 504 Gateway Timeout error typically indicate to a site reliability engineer?",
             "options": ["The client sent invalid authentication headers", "The requested page was deleted from disk", "An upstream backend server did not respond to the gateway/proxy within the configured timeout window", "The client browser ran out of local memory"],
             "correct_index": 2, "explanation": "HTTP 504 signifies that a gateway or reverse proxy timed out waiting for a response from an upstream service."},
            {"id": "e_5", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Kubernetes Pods",
             "question": "What is the smallest deployable computing unit that can be created and managed in Kubernetes?",
             "options": ["Pod", "NodePool", "Deployment", "Service"],
             "correct_index": 0, "explanation": "In Kubernetes, a Pod is the smallest deployable execution unit wrapping one or more tightly coupled containers."},
            {"id": "e_6", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Dockerfile Caching",
             "question": "Why is 'COPY package.json .' placed before 'COPY . .' in efficient Dockerfiles?",
             "options": ["To prevent JavaScript from compiling", "To leverage Docker layer caching and avoid re-installing dependencies when only application source code changes", "To delete the node_modules folder", "To encrypt package dependencies"],
             "correct_index": 1, "explanation": "Docker reuses cached layers until a modified instruction; copying dependency manifests first skips reinstall on code-only edits."},
            {"id": "e_7", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Terraform Init",
             "question": "Which command must be executed first in a new directory to download required provider plugins before running any Terraform workflow?",
             "options": ["terraform init", "terraform plan", "terraform apply", "terraform refresh"],
             "correct_index": 0, "explanation": "'terraform init' downloads configured providers, initializes modules, and prepares backend state storage."},
            {"id": "e_8", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "CI/CD Triggers",
             "question": "In GitHub Actions workflows, what is the function of an 'on: push' trigger?",
             "options": ["It deletes the repository on every push", "It executes automated pipeline jobs whenever new commits are pushed to matching repository branches", "It converts YAML into HTML", "It stops all cloud instances"],
             "correct_index": 1, "explanation": "'on: push' triggers workflow runs automatically whenever commits are pushed to matching branches or tags."},
            {"id": "e_9", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Kubernetes Configuration",
             "question": "Which Kubernetes object stores non-confidential key-value configuration separately from container images?",
             "options": ["ConfigMap", "Ingress", "HorizontalPodAutoscaler", "DaemonSet"],
             "correct_index": 0, "explanation": "ConfigMaps store non-sensitive key-value configuration injected as env vars or mounted files, while Secrets store sensitive credentials."},
            {"id": "e_10", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Linux File Permissions",
             "question": "Which numeric Linux permission mode grants read, write, and execute to the owner and read-execute only to group and others (rwxr-xr-x)?",
             "options": ["chmod 755", "chmod 644", "chmod 777", "chmod 600"],
             "correct_index": 0, "explanation": "7 (4+2+1=rwx) for owner and 5 (4+0+1=r-x) for group and others maps to permission mode 755."},
            {"id": "e_11", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Systemd Service Logs",
             "question": "Which command inspects logs recorded by systemd's journal for the 'nginx.service' unit on Linux?",
             "options": ["journalctl -u nginx.service", "systemctl mask nginx.service", "iptables -L nginx", "df -h /var/log"],
             "correct_index": 0, "explanation": "'journalctl -u <unit>' queries systemd's binary journal specifically for logs produced by that service unit."},
            {"id": "cs_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Process vs Thread",
             "question": "In operating system theory, what is a fundamental difference between a Process and a Thread?",
             "options": ["Processes have independent virtual address spaces, while threads within a process share the same memory space", "Threads run in user space while processes run only in firmware", "Processes cannot execute code", "Threads cannot access CPU registers"],
             "correct_index": 0, "explanation": "Processes are isolated with private memory address spaces; threads share heap and file descriptors within their parent process."},
            {"id": "cs_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: TCP Reliability",
             "question": "Why is TCP preferred over UDP for configuration transfers and standard HTTP/1.1 web traffic?",
             "options": ["TCP guarantees reliable, ordered packet delivery with error detection and retransmission", "TCP operates without network packets", "UDP cannot use port numbers", "TCP packets never experience network latency"],
             "correct_index": 0, "explanation": "TCP provides sequenced, acknowledged delivery and retransmission, ensuring intact configuration and HTTP payloads."},
            {"id": "cs_3_e", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Virtual Memory",
             "question": "What triggers a Linux kernel Out-Of-Memory (OOM) killer invocation inside a cgroup-limited container?",
             "options": ["Container memory usage reaches its configured hard cgroup limit and cannot reclaim enough pages", "CPU utilization exceeds 50% for two seconds", "The container writes a large file to /tmp on overlayfs", "An external client closes a TCP socket cleanly"],
             "correct_index": 0, "explanation": "When container anonymous memory hits its cgroup limit with no swap/reclaim headroom, the OOM killer terminates processes inside that cgroup."},
        ]
        medium_mcqs = [
            {"id": "m_1", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Kubernetes CrashLoopBackOff",
             "question": "When a Kubernetes Pod enters a 'CrashLoopBackOff' state right after deployment, which diagnostic sequence surfaces the root failure fastest?",
             "options": ["Restart every worker node in the cluster", "Run 'kubectl logs <pod-name> --previous' and 'kubectl describe pod <pod-name>' to inspect container exit codes and events", "Delete the Deployment and switch to NodePort", "Increase Ingress proxy buffer size"],
             "correct_index": 1, "explanation": "'--previous' captures stdout/stderr from the terminated container instance and 'describe' shows OOMKilled or probe failure events."},
            {"id": "m_2", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Docker Networking Modes",
             "question": "How does Docker 'bridge' networking differ from 'host' networking for a container listening on port 8080?",
             "options": ["Bridge mode isolates the container behind NAT requiring explicit port publishing (-p), whereas host mode shares the host network namespace directly", "Bridge mode disables loopback interfaces", "Host mode allocates a separate private subnet per container", "Bridge mode blocks outbound DNS queries"],
             "correct_index": 0, "explanation": "Bridge creates an isolated network namespace with NAT and '-p' port mappings; host mode binds ports straight onto the host interface."},
            {"id": "m_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Nginx Reverse Proxy",
             "question": "In an Nginx virtual host behind TLS termination, why is 'proxy_set_header X-Forwarded-Proto $scheme;' configured alongside 'proxy_pass'?",
             "options": ["So the upstream HTTP backend knows whether the original client request arrived over HTTPS or HTTP", "To compile C++ upstream modules at reload time", "To cache static assets in browser localStorage", "To disable TCP keepalive toward upstreams"],
             "correct_index": 0, "explanation": "TLS is often terminated at Nginx; forwarding X-Forwarded-Proto lets backend apps generate correct HTTPS redirects and cookie flags."},
            {"id": "m_4", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Kubernetes Autoscaling",
             "question": "A HorizontalPodAutoscaler (HPA) targets 70% CPU utilization, yet replica count never scales and shows '<unknown>/70%'. Which missing dependency causes this?",
             "options": ["The cluster lacks a healthy Metrics Server providing pod CPU measurements to metrics.k8s.io, or pods lack CPU requests", "The Service uses ClusterIP instead of LoadBalancer", "The container image uses Alpine Linux", "Terraform remote state locking is disabled"],
             "correct_index": 0, "explanation": "HPA computes percentage utilization from pods' resource requests divided into Metrics Server readings; without either, target utilization stays <unknown>."},
            {"id": "m_5", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Terraform State Locking",
             "question": "Why is remote state locking (for example S3 state with native lockfile or DynamoDB lock) essential for CI/CD Terraform pipelines?",
             "options": ["It prevents two concurrent 'terraform apply' runs from mutating cloud resources simultaneously and corrupting state", "It encrypts container images in ECR", "It skips provider authentication checks", "It eliminates the need for 'terraform plan'"],
             "correct_index": 0, "explanation": "Remote locking serializes state mutations so parallel applies cannot overwrite or drift remote infrastructure state."},
            {"id": "m_6", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Container Secrets Handling",
             "question": "Why does mounting Kubernetes Secrets at runtime beat baking API keys via ENV directives in a Dockerfile?",
             "options": ["Dockerfile ENV layers stay embedded in image history readable by anyone who pulls the image from the registry", "Docker fails to parse environment variables longer than 16 bytes", "Kubernetes Secrets speed up container CPU scheduling", "Runtime mounts automatically rotate keys every minute"],
             "correct_index": 0, "explanation": "Image layers and 'docker inspect' expose build-time ENV secrets to any registry consumer, unlike runtime secret mounts."},
            {"id": "m_7", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Prometheus Monitoring",
             "question": "Why does a PromQL alert comparing 'rate(http_requests_total[5m])' handle counter resets cleanly when a pod restarts?",
             "options": ["rate() automatically detects monotonic drops when a process restarts and adjusts the per-second increase across the window", "http_requests_total writes directly to PostgreSQL", "Prometheus caches old pod memory snapshots on disk", "rate() converts HTTP 500 errors into histograms"],
             "correct_index": 0, "explanation": "Prometheus counters reset to zero on pod restart; rate() accounts for counter resets while computing average per-second growth."},
            {"id": "cs_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Core CS: DNS Records",
             "question": "A CDN exposes rotating edge IPs under 'cdn.example.net'. Why should 'static.company.com' point there with a CNAME (or ALIAS) instead of a fixed A record?",
             "options": ["A CNAME aliases to the canonical CDN hostname so DNS resolution follows CDN IP updates, whereas an A record hardcodes an IPv4 address that breaks on rotation", "CNAME records encrypt HTTP payloads in DNS", "A records cannot resolve subdomains", "CNAME disables DNS TTL caching"],
             "correct_index": 0, "explanation": "An A record binds to one IPv4 address; a CNAME delegates resolution to the provider's dynamic canonical record."},
        ]
        hard_mcqs = [
            {"id": "h_1", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "Kubernetes OOM & Probes",
             "question": "A Java 17 microservice pod has limits.memory=512Mi, -Xmx450m, and readinessProbe periodSeconds=5. Under load spikes it exits with Reason=OOMKilled (Exit Code 137) even though heap usage logged at 410Mi. What is the most likely root cause?",
             "options": ["Off-heap JVM overhead (Metaspace, thread stacks, direct buffers, native code cache) plus heap pushed container RSS past the 512Mi cgroup limit", "The readinessProbe deleted the pod after returning HTTP 503", "Kubernetes killed the pod because requests.cpu was lower than limits.cpu", "The container image used a non-root UID in the Dockerfile"],
             "correct_index": 0, "explanation": "Container memory limits enforce total cgroup RSS, not just JVM heap (-Xmx). With -Xmx450m out of 512Mi, Metaspace and thread stacks exceed 512Mi and trigger OOMKilled (137)."},
            {"id": "h_2", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "Terraform State & Replacement",
             "question": "Reviewing 'terraform plan' after renaming a stateful AWS RDS instance resource block from 'aws_db_instance.main' to 'aws_db_instance.primary', the plan reports '-/+ destroy and then create replacement' with '# aws_db_instance.main will be destroyed'. Which action renames the resource cleanly without downtime?",
             "options": ["Add a 'moved { from = aws_db_instance.main to = aws_db_instance.primary }' block (or run 'terraform state mv') before applying", "Run 'terraform apply -replace=aws_db_instance.primary'", "Delete terraform.tfstate and re-run 'terraform apply'", "Run 'terraform taint aws_db_instance.main' before apply"],
             "correct_index": 0, "explanation": "Renaming an HCL address without state mapping makes Terraform plan destroy + recreate. A 'moved' block or 'terraform state mv' updates the state address safely with zero recreation."},
            {"id": "h_3", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "Kubernetes Service Routing",
             "question": "A newly deployed ClusterIP Service routes zero traffic: 'curl http://billing-svc:8080' hangs/refuses connections, and 'kubectl get endpoints billing-svc' shows '<none>', although 3 billing Pods are Running and Ready. What check pinpoints the mismatch?",
             "options": ["Compare Service.spec.selector labels against the Pods' metadata.labels (and check targetPort matches containerPort)", "Increase Pod replicas from 3 to 6 in the Deployment", "Switch the Deployment's imagePullPolicy to Always", "Add a livenessProbe with initialDelaySeconds=60 to the Pods"],
             "correct_index": 0, "explanation": "Empty Endpoints ('<none>') on Ready pods means no pod labels match the Service's selector; endpoints are populated strictly by selector matching plus readiness."},
            {"id": "h_4", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "GitHub Actions CI/CD",
             "question": "A CI pipeline deploys two services to staging on every commit using concurrency-disabled workflow runs. Developer A pushes commit C1 (takes 6 min), and 30s later Developer B pushes C2 (takes 2 min), leaving staging running older C1 code after both jobs finish green. Which workflow change fixes this race safely?",
             "options": ["Set workflow 'concurrency: { group: deploy-staging, cancel-in-progress: false }' (or serialize deploy jobs) so C2 waits behind C1 instead of finishing earlier", "Run both jobs with 'strategy.max-parallel: 2' inside one matrix", "Increase runner timeout-minutes from 15 to 60", "Replace 'on: push' with 'schedule: cron' every 15 minutes"],
             "correct_index": 0, "explanation": "Unordered parallel deploy jobs allow faster C2 to finish first and later C1 to overwrite staging. A concurrency group queues deploys FIFO while preserving cancellation safety."},
            {"id": "h_5", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "Linux Disk & File Descriptors",
             "question": "An Nginx server logs 'No space left on device (28)' when writing access logs, yet 'df -h /var/log' shows only 42% disk block usage. Meanwhile 'df -i /var/log' shows IUse% = 100%, or 'lsof +L1' lists a 30GB deleted log file still open. Why wasn't deleting the old file enough if 'lsof +L1' shows it '(deleted)'?",
             "options": ["An active process still holds an open file descriptor to the unlinked file, preventing the kernel from freeing its disk blocks or inodes until reload/reopen", "ext4 reserves 60% of disk blocks exclusively for root systemd journals", "df -h only reports RAM usage inside /tmp", "Rotating logs requires rebooting the kernel to update the partition table"],
             "correct_index": 0, "explanation": "Unlinking a filename removes only the directory entry; filesystem blocks remain allocated until every open file descriptor is closed via process reload/logrotate copytruncate/USR1."},
            {"id": "h_6", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "Kubernetes Readiness & Traffic Drain",
             "question": "During rolling updates of a Stateful API on Kubernetes, Envoy/kube-proxy keeps routing requests to a terminating Pod for ~2 seconds after SIGTERM begins, returning 502 errors. Even with a healthy readinessProbe, why do in-flight connections fail on termination?",
             "options": ["Pod endpoints removal from kube-proxy/EndpointSlices happens asynchronously in parallel with SIGTERM, so apps need a `preStop` sleep hook before shutting down their listener", "Kubernetes deletes the Pod's PersistentVolumeClaim before sending SIGTERM", "readinessProbe intervals ignore HTTP status 500 during shutdown", "Services only drain connections if `restartPolicy: Never` is configured"],
             "correct_index": 0, "explanation": "SIGTERM races EndpointSlice propagation across nodes; adding a brief `preStop` delay lets load balancers stop sending new traffic before the process closes its socket."},
        ]

    elif domain == "Data Science":
        easy_mcqs = [
            {"id": "e_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "SQL Aggregations",
             "question": "In SQL, which clause groups table rows sharing the same column values for aggregate calculations like COUNT or SUM?",
             "options": ["GROUP BY", "ORDER BY", "JOIN ON", "LIMIT"],
             "correct_index": 0, "explanation": "GROUP BY partitions rows into summary groups for aggregate functions such as COUNT, SUM, and AVG."},
            {"id": "e_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Pandas Missing Values",
             "question": "In Pandas, which method replaces NaN / missing values with a designated constant or column mean?",
             "options": ["df.fillna()", "df.dropna()", "df.pop()", "df.groupby()"],
             "correct_index": 0, "explanation": "fillna() imputes missing values, whereas dropna() removes rows or columns containing NaNs."},
            {"id": "e_3", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Descriptive Statistics",
             "question": "Why is the Median often preferred over the Mean when summarizing right-skewed income or latency data?",
             "options": ["The Median is robust to extreme high outliers", "The Mean cannot be calculated for positive numbers", "The Median uses integer division only", "The Mean is always equal to the mode"],
             "correct_index": 0, "explanation": "The median (50th percentile) resists extreme tail outliers, whereas the arithmetic mean shifts strongly toward outliers."},
            {"id": "e_4", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Relational Keys",
             "question": "What is the primary role of a Foreign Key in relational database modeling?",
             "options": ["To enforce referential integrity between child rows and referenced parent primary keys", "To encrypt user passwords", "To sort SELECT query outputs automatically", "To compress numeric columns on disk"],
             "correct_index": 0, "explanation": "Foreign keys enforce valid parent-child links across tables so orphan references cannot be inserted."},
            {"id": "e_5", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "SQL WHERE vs HAVING",
             "question": "What is the key execution distinction between WHERE and HAVING in SQL queries?",
             "options": ["WHERE filters individual rows before aggregation; HAVING filters aggregated groups after GROUP BY", "WHERE only compares strings; HAVING compares integers", "HAVING is used exclusively inside JOIN clauses", "WHERE cannot filter indexed columns"],
             "correct_index": 0, "explanation": "WHERE removes raw rows prior to grouping, whereas HAVING evaluates conditions on post-GROUP BY aggregates."},
            {"id": "e_6", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Pandas Selection",
             "question": "In Pandas, how does 'df.iloc' differ fundamentally from 'df.loc'?",
             "options": ["'df.iloc' indexes strictly by integer positions, whereas 'df.loc' indexes by row/column labels or boolean masks", "'df.iloc' only reads string columns", "'df.loc' deletes selected rows permanently", "'df.iloc' mutates CSV files on disk"],
             "correct_index": 0, "explanation": "iloc performs 0-based positional indexing; loc looks up explicit index/column labels."},
            {"id": "e_7", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Data Distributions",
             "question": "Which chart type is most appropriate for visualizing the empirical frequency distribution of a continuous numerical variable?",
             "options": ["Histogram", "Pie Chart", "Stacked Bar Chart of Categories", "Sankey Diagram"],
             "correct_index": 0, "explanation": "Histograms partition continuous numerical ranges into bins and show observation counts or density per bin."},
            {"id": "e_8", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Feature Scaling",
             "question": "What is the primary objective of Min-Max feature scaling?",
             "options": ["To linearly rescale numerical features into a bounded range, typically [0, 1]", "To convert numeric columns into one-hot strings", "To drop rows containing outliers", "To make variance equal to zero"],
             "correct_index": 0, "explanation": "Min-Max scaling normalizes each feature into [0, 1] so large-scale attributes do not dominate distance calculations."},
            {"id": "e_9", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "SQL Deduplication",
             "question": "Which SQL clause ensures duplicate rows are eliminated from the final result set of a SELECT query?",
             "options": ["SELECT DISTINCT", "SELECT UNIQUE_KEY", "ORDER BY UNIQUE", "GROUP OFFSET"],
             "correct_index": 0, "explanation": "SELECT DISTINCT deduplicates identical projected output rows before returning results."},
            {"id": "e_10", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Statistical Hypothesis Testing",
             "question": "In frequentist A/B testing with significance level alpha = 0.05, what does a p-value of 0.01 justify?",
             "options": ["Rejecting the null hypothesis because observing a result this extreme by chance is below the 5% threshold", "Confirming the alternative hypothesis has a 99% revenue lift", "Increasing sample size until p reaches 0.50", "Discarding all control-group observations"],
             "correct_index": 0, "explanation": "A p-value below alpha (0.01 < 0.05) rejects the null hypothesis under the configured Type I error threshold."},
            {"id": "e_11", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Pandas Aggregations",
             "question": "Which Pandas method computes summary statistics (count, mean, std, quartiles) across numeric DataFrame columns in one call?",
             "options": ["df.describe()", "df.pivot()", "df.melt()", "df.astype()"],
             "correct_index": 0, "explanation": "df.describe() returns count, mean, standard deviation, min, quartiles, and max for numerical columns."},
            {"id": "cs_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Binary Search",
             "question": "What is the worst-case time complexity of binary search on a sorted array of N elements?",
             "options": ["O(log N)", "O(1)", "O(N)", "O(N^2)"],
             "correct_index": 0, "explanation": "Binary search halves the remaining search interval on every comparison, yielding O(log N) worst-case time."},
            {"id": "cs_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Cache Locality",
             "question": "Why do contiguous numerical arrays generally scan faster than pointer-linked lists during vectorized analytics?",
             "options": ["Contiguous memory exploits CPU hardware cache-line prefetching (spatial locality) and SIMD instructions", "Linked lists cannot store IEEE floats", "Arrays bypass system RAM entirely", "Pointer dereferencing runs on a separate network card"],
             "correct_index": 0, "explanation": "Contiguous storage packs elements into sequential cache lines, minimizing cache misses and enabling SIMD loops."},
            {"id": "cs_3_e", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Database Indexes",
             "question": "What trade-off does adding a B-Tree index to a frequently updated transactional table introduce?",
             "options": ["Faster indexed reads/lookups at the cost of extra disk storage and slower INSERT/UPDATE/DELETE maintenance", "Faster INSERTs but slower point-lookup SELECTs", "Automatic deduplication of all non-key columns", "Zero disk usage for table rows"],
             "correct_index": 0, "explanation": "B-Tree indexes accelerate lookups and range scans, while writes must maintain both table heap and index pages."},
        ]
        medium_mcqs = [
            {"id": "m_1", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "SQL Window Functions",
             "question": "In SQL window queries, what output do RANK() and DENSE_RANK() produce on values [100, 90, 90, 80] sorted descending?",
             "options": ["RANK() produces 1, 2, 2, 4; DENSE_RANK() produces 1, 2, 2, 3", "RANK() produces 1, 2, 3, 4; DENSE_RANK() produces 1, 2, 2, 4", "Both functions omit the second 90 row", "DENSE_RANK() assigns ties to rank 0"],
             "correct_index": 0, "explanation": "RANK() leaves a gap equal to tie count (skipping 3), while DENSE_RANK() assigns consecutive integers without gaps."},
            {"id": "m_2", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Class Imbalance",
             "question": "When evaluating a fraud classifier on transactions with 99.5% non-fraud and 0.5% fraud, why is Accuracy alone misleading?",
             "options": ["A dummy model predicting 'non-fraud' for every row gets 99.5% accuracy while achieving 0% fraud recall", "Accuracy cannot be computed for binary targets", "False positives are ignored in precision calculations", "Imbalanced targets cause floating-point underflow"],
             "correct_index": 0, "explanation": "Accuracy reflects majority class dominance; Precision-Recall AUC, F1, and Recall expose zero detection on rare positives."},
            {"id": "m_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Data Leakage",
             "question": "How does preprocessing cause data leakage in a tabular cross-validation pipeline?",
             "options": ["Fitting a StandardScaler or SimpleImputer on the combined dataset before splitting into train and validation folds", "Using sklearn Pipeline inside GridSearchCV", "Dropping an ID column prior to modeling", "Evaluating RMSE on the holdout test split"],
             "correct_index": 0, "explanation": "Computing global means/variances before splitting leaks validation distribution parameters into training transforms."},
            {"id": "m_4", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Cross-Validation",
             "question": "Why is Stratified K-Fold preferred over standard K-Fold when validating a rare-event binary classifier?",
             "options": ["Stratified K-Fold preserves the minority class proportion inside every fold, stabilizing fold validation metrics", "Stratified K-Fold oversamples minority rows in test sets", "Standard K-Fold trains only on one fold", "Stratified K-Fold doubles feature dimensionality"],
             "correct_index": 0, "explanation": "Stratification prevents an unlucky random split from yielding a fold with nearly zero positive labels."},
            {"id": "m_5", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Pandas Joins",
             "question": "When merging orders (10k rows) with customers (2k rows) via 'orders.merge(customers, on=\"customer_id\", how=\"left\")', the result grows unexpectedly to 14k rows. What happened?",
             "options": ["'customers' contains duplicate 'customer_id' values causing one-to-many row multiplication during the merge", "left merge automatically inserts empty summary rows", "orders with NULL customer_id were duplicated 5 times", "merge() appended customers columns vertically"],
             "correct_index": 0, "explanation": "Duplicate keys in the right DataFrame match multiple times per left row, multiplying output row count; validate='many_to_one' catches this."},
            {"id": "m_6", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Bias-Variance Tradeoff",
             "question": "A gradient-boosted tree shows 0.02 log-loss on training folds and 0.68 log-loss on validation folds after increasing max_depth to 15. Which diagnosis fits?",
             "options": ["High variance / overfitting: the deep trees are memorizing training noise instead of general patterns", "High bias / underfitting due to too few features", "Perfect calibration across all cohorts", "Test-set features were scaled with log1p"],
             "correct_index": 0, "explanation": "A wide train-vs-validation performance gap combined with high model depth points directly to overfitting."},
            {"id": "m_7", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Precision vs Recall",
             "question": "In high-risk medical screening where missed diagnoses carry severe clinical harm, which threshold trade-off is usually prioritized?",
             "options": ["Higher Recall (Sensitivity) to minimize False Negatives, accepting more confirmatory follow-ups", "Higher Precision by raising threshold to 0.99", "Maximizing raw Accuracy regardless of class balance", "Minimizing True Positives"],
             "correct_index": 0, "explanation": "Raising Recall minimizes False Negatives (missed patients) when missing a true positive is far costlier than a false alarm."},
            {"id": "cs_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Core CS: Columnar Formats",
             "question": "Why does an analytical warehouse query ('SELECT SUM(revenue) FROM events WHERE year=2025') run vastly faster over Apache Parquet than CSV?",
             "options": ["Parquet stores values by column and keeps min/max row-group stats, reading only the 'revenue' and 'year' column blocks instead of parsing full rows", "Parquet stores precomputed SUMs for every possible WHERE clause", "CSV files cannot be read sequentially in Python", "Parquet strips all decimal digits to shorten reads"],
             "correct_index": 0, "explanation": "Column pruning and row-group metadata skip irrelevant columns and blocks, dramatically cutting I/O bandwidth."},
        ]
        hard_mcqs = [
            {"id": "h_1", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "SQL JOIN & Filter Trap",
             "question": "An analyst runs:\n`SELECT u.id, COUNT(o.id) FROM users u LEFT JOIN orders o ON u.id = o.user_id WHERE o.status = 'paid' GROUP BY u.id;`\nWhy are users with zero paid orders silently missing from the result?",
             "options": ["The WHERE clause checks 'o.status = paid' after the LEFT JOIN, discarding unmatched rows where o.status is NULL; moving the filter into the ON clause preserves zero-order users", "LEFT JOIN discards any user with zero matching orders before WHERE executes", "COUNT(o.id) raises an error on NULLs and drops the group", "GROUP BY u.id filters out rows where COUNT equals zero"],
             "correct_index": 0, "explanation": "Filtering the nullable right table in WHERE turns a LEFT JOIN into an effective INNER JOIN; placing `o.status = 'paid'` in the JOIN ON predicate keeps unmatched left rows."},
            {"id": "h_2", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "Temporal Data Leakage",
             "question": "A customer churn model trained with random 5-fold CV reaches 0.94 ROC-AUC offline, yet scores 0.58 ROC-AUC when scored daily in production. Inspection reveals 'days_since_last_support_ticket' was computed from full event history before splitting rows across months. What caused the drop?",
             "options": ["Random CV mixed future customer behavior from later months into training folds (temporal leakage), whereas time-ordered validation blocks future-to-past leakage", "StandardScaler was omitted on categorical ZIP codes", "Production inference ran on 64-bit floats instead of 32-bit floats", "ROC-AUC decreases linearly whenever dataset size exceeds 100k rows"],
             "correct_index": 0, "explanation": "Time-series/panel entities need time-based split boundaries and point-in-time feature cutoffs; random k-fold leaks future events into past predictions."},
            {"id": "h_3", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "A/B Experiment Novelty & Peeking",
             "question": "An A/B test configured for a fixed 2-week horizon (N=20,000 per arm) is checked every hour; on Day 2 p=0.03 and a teammate wants to stop early and ship Variant B. Why is stopping immediately statistically invalid without a sequential testing correction?",
             "options": ["Repeated peeking inflates the cumulative false-positive rate well above alpha=0.05 (optional stopping bias) and exaggerates early novelty effects", "Chi-square tests require sample sizes divisible by 14", "Stopping early lowers statistical power below zero", "Standard error increases linearly with additional samples"],
             "correct_index": 0, "explanation": "Unadjusted repeated significance testing turns multiple looks into family-wise Type I error inflation; sequential alpha spending or fixed horizons are required."},
            {"id": "h_4", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "SQL Count Distinct Fan-Out",
             "question": "Joining `orders (1 row/order)` with both `order_items (avg 3 rows/order)` and `order_payments (avg 2 rows/order)` on `order_id`, an analyst computes `SUM(o.total_amount)` and gets 6x the real revenue. Which SQL rewrite fixes this fan-out cleanly?",
             "options": ["Pre-aggregate `order_items` and `order_payments` to 1 row per `order_id` in CTEs before joining `orders`", "Replace INNER JOIN with CROSS JOIN to deduplicate totals", "Use `SUM(DISTINCT o.total_amount)` across the entire dataset", "Move `SUM(o.total_amount)` into a HAVING clause"],
             "correct_index": 0, "explanation": "Joining two 1-to-many child tables multiplies rows (3x2=6); DISTINCT fails whenever two different orders share the same dollar total. Pre-aggregating CTEs preserves exact grain."},
            {"id": "h_5", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "Regression Multicollinearity",
             "question": "After adding `income_usd` and `income_eur` (almost exact linear multiples, VIF > 100) into an unregularized OLS linear regression predicting loan default, overall R^2 barely changes while the two income coefficients flip to large opposite signs (+4.2 and -4.1) with high p-values. What does this indicate?",
             "options": ["Severe multicollinearity inflates coefficient variance and makes individual weights unstable without necessarily hurting in-sample R^2", "Target leakage from the holdout set reversed the sign of both features", "Gradient descent diverged because the learning rate was 0.001", "The target column must be binary-encoded before computing VIF"],
             "correct_index": 0, "explanation": "Collinear predictors make X^T X nearly singular, causing huge offsetting weights and inflated standard errors; dropping one redundant feature or applying Ridge stabilizes estimates."},
            {"id": "h_6", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "PostgreSQL Composite Index Order",
             "question": "A telemetry table `(tenant_id, created_at, status)` has a single composite B-tree index on `(created_at, tenant_id)`. Queries filtering `WHERE tenant_id = $1 AND created_at >= NOW() - INTERVAL '1 hour'` still do slow wide range scans when traffic spikes. Reordering the index to `(tenant_id, created_at)` speeds them up 40x. Why?",
             "options": ["Putting equality column `tenant_id` first narrows the B-tree search to one tenant slice before scanning the `created_at` range", "B-tree indexes ignore `>=` predicates on timestamps unless `tenant_id` is UUIDv4", "PostgreSQL forbids equality predicates on the second key of any index", "Dropping `tenant_id` from the index doubles hash bucket capacity"],
             "correct_index": 0, "explanation": "Equality-first composite indexes keep each tenant's timestamps contiguous; leading with a range column forces scanning all tenants within the time window."},
        ]

    elif domain == "AI / ML":
        easy_mcqs = [
            {"id": "e_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Learning Paradigms",
             "question": "What distinguishes Supervised Learning from Unsupervised Learning?",
             "options": ["Supervised learning trains on labeled input-target pairs; unsupervised learning finds structure in unlabeled inputs", "Supervised learning runs without loss functions", "Unsupervised learning requires human labels on every batch", "Supervised learning applies only to image data"],
             "correct_index": 0, "explanation": "Supervised models learn input-to-label mappings from ground truth; unsupervised methods cluster or embed unlabeled data."},
            {"id": "e_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Overfitting Symptoms",
             "question": "Which empirical loss curve pattern clearly signals an overfitted neural network?",
             "options": ["Near-zero training loss paired with significantly rising validation loss", "High loss on both training and validation splits", "Constant zero gradients on every epoch", "Identical predictions for all samples"],
             "correct_index": 0, "explanation": "Overfitting occurs when capacity memorizes training samples instead of generalizing to unseen validation data."},
            {"id": "e_3", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Activation Functions",
             "question": "What is the mathematical definition of the standard ReLU activation function?",
             "options": ["f(x) = max(0, x)", "f(x) = 1 / (1 + e^-x)", "f(x) = x^2", "f(x) = tanh(x)"],
             "correct_index": 0, "explanation": "ReLU passes positive values linearly and zeros out negative pre-activations: max(0, x)."},
            {"id": "e_4", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Vector Embeddings",
             "question": "In modern NLP and retrieval systems, what is an Embedding?",
             "options": ["A dense continuous numerical vector encoding semantic meaning so related concepts sit closer in vector space", "A regex lookup dictionary of misspellings", "An asymmetric encryption hash", "A GPU hardware driver"],
             "correct_index": 0, "explanation": "Embeddings project discrete text/items into dense continuous geometry where cosine/dot proximity reflects meaning."},
            {"id": "e_5", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Training Epochs",
             "question": "In gradient-based training, what does one 'Epoch' represent?",
             "options": ["One full pass over the entire training dataset", "One gradient step on a single sample", "Saving one checkpoint file to disk", "Evaluating one token during inference"],
             "correct_index": 0, "explanation": "An epoch equals traversing all batches of the training set once; multiple gradient steps happen within an epoch."},
            {"id": "e_6", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Learning Rate",
             "question": "What role does the 'Learning Rate' hyperparameter play in Gradient Descent?",
             "options": ["It scales the parameter update step size opposite to the loss gradient", "It fixes the vocabulary size of the tokenizer", "It defines the validation split percentage", "It sets batch GPU memory allocation"],
             "correct_index": 0, "explanation": "Learning rate controls step magnitude along the negative gradient; too high diverges, too low stalls."},
            {"id": "e_7", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Binary Output Activation",
             "question": "Which output activation function produces a calibrated [0, 1] class probability for single-label binary classification?",
             "options": ["Sigmoid", "Softmax over 10 outputs", "Unbounded ReLU", "Argmax"],
             "correct_index": 0, "explanation": "Sigmoid maps real logits to probabilities in (0, 1) suited for binary cross-entropy loss."},
            {"id": "e_8", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Categorical Encoding",
             "question": "How does One-Hot Encoding transform a nominal feature having N distinct categories?",
             "options": ["Creates N binary indicator features where one index equals 1 and the other N-1 equal 0", "Maps each category string to sequential integers 1..N assuming ordinal order", "Hashes categories into floating weights", "Deletes infrequent categories automatically"],
             "correct_index": 0, "explanation": "One-hot encoding creates orthogonal binary indicators without implying artificial numerical ordering."},
            {"id": "e_9", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "RAG Chunking",
             "question": "Why are long documents split into overlapping text chunks before indexing into a Retrieval-Augmented Generation (RAG) vector store?",
             "options": ["So dense retrieval stays within embedding/LLM context limits without cutting facts in half at hard boundaries", "Because cosine similarity only accepts strings under 20 bytes", "To prevent PostgreSQL tables from supporting SQL", "Because GPUs cannot batch strings longer than one sentence"],
             "correct_index": 0, "explanation": "Overlap preserves sentence continuity across boundaries while keeping chunk length tightly focused for precise semantic retrieval."},
            {"id": "e_10", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "PyTorch Evaluation Mode",
             "question": "In PyTorch, what happens if you forget to call 'model.eval()' before running validation or test inference?",
             "options": ["Layers like Dropout remain active and BatchNorm uses mini-batch stats instead of running averages, distorting outputs", "PyTorch automatically raises a RuntimeError on forward()", "Model weights are deleted from GPU VRAM", "All tensors convert from float32 to int8"],
             "correct_index": 0, "explanation": "model.eval() disables Dropout randomness and switches BatchNorm to frozen population running statistics."},
            {"id": "e_11", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Cosine Similarity",
             "question": "What does Cosine Similarity measure between two non-zero embedding vectors A and B?",
             "options": ["The cosine of the angle between them, independent of vector Euclidean magnitude", "The sum of elementwise absolute differences", "The exact product of their string lengths", "The L2 squared Euclidean norm alone"],
             "correct_index": 0, "explanation": "Cosine similarity normalizes dot product by vector norms, measuring directional alignment from -1 to +1."},
            {"id": "cs_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Matrix Dimensions",
             "question": "If matrix A has shape (M x K) and matrix B has shape (K x N), what is the shape of matrix product C = A * B?",
             "options": ["(M x N)", "(K x K)", "(M x M)", "(N x M)"],
             "correct_index": 0, "explanation": "Matrix multiplication contracts inner dimension K, producing shape (M x N)."},
            {"id": "cs_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: GPU Parallelism",
             "question": "Why do GPUs dramatically outperform CPUs on large dense neural network matrix multiplications?",
             "options": ["GPUs schedule thousands of concurrent SIMT/SIMD arithmetic cores and high-bandwidth VRAM tailored for tensor ops", "GPUs have higher single-thread clock speeds than any CPU", "GPUs never transfer tensors over PCIe", "CPUs cannot execute IEEE floating-point arithmetic"],
             "correct_index": 0, "explanation": "GPUs trade large per-core control logic for massive parallel ALU arrays and memory bandwidth suited to GEMM."},
            {"id": "cs_3_e", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Floating Point Precision",
             "question": "Why is mixed precision (FP16 / BF16) widely used when training large transformers on modern accelerators?",
             "options": ["Half-precision halves activation/weight memory footprint and exploits faster Tensor Core matrix throughput", "FP16 guarantees higher numerical accuracy than FP64", "BF16 eliminates the need for backpropagation", "FP16 stores two characters per byte"],
             "correct_index": 0, "explanation": "BF16/FP16 halves memory bandwidth and VRAM usage while unlocking high-throughput Tensor Core instructions."},
        ]
        medium_mcqs = [
            {"id": "m_1", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Loss Functions",
             "question": "Why is Binary Cross-Entropy preferred over Mean Squared Error (MSE) when training logistic/sigmoid classifiers?",
             "options": ["Cross-entropy cancels sigmoid saturation gradients and penalizes confident wrong predictions strongly", "MSE cannot differentiate positive targets", "Cross-entropy removes all local minima", "MSE requires matrix inversion on every step"],
             "correct_index": 0, "explanation": "MSE multiplied by tiny sigmoid derivative stalls updates near 0 or 1; cross-entropy keeps gradients proportional to error."},
            {"id": "m_2", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Dropout Mechanics",
             "question": "During inference after training with Dropout(p=0.5), why are activations scaled (inverted dropout during training) rather than zeroed?",
             "options": ["To keep the expected activation magnitude consistent between stochastic training and deterministic inference", "Because PyTorch loses random number generators in eval mode", "Scaling increases test-time batch latency cleanly", "To zero out negative ReLU neurons during testing"],
             "correct_index": 0, "explanation": "Training drops p fraction of units and scales survivors by 1/(1-p), so inference runs full deterministic networks without expectation shift."},
            {"id": "m_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Classification Tradeoffs",
             "question": "What does the F1-Score compute, and when is it more informative than ROC-AUC?",
             "options": ["The harmonic mean of Precision and Recall at a specific threshold, useful under severe positive class imbalance", "The geometric mean of Accuracy and Specificity", "The integral of true-positive vs false-negative rates", "The linear difference between Recall and Precision"],
             "correct_index": 0, "explanation": "F1 penalizes extreme imbalance between precision and recall at the operating threshold without being inflated by abundant true negatives."},
            {"id": "m_4", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "AdamW Warmup",
             "question": "Why do transformer training recipes combine AdamW with a linear Learning Rate Warmup over early steps?",
             "options": ["Early adaptive variance estimates are noisy when weights are random; warmup avoids large destabilizing early steps", "Warmup skips computing gradients for the first 10 epochs", "Warmup permanently freezes LayerNorm parameters", "AdamW rejects non-zero learning rates at step 0"],
             "correct_index": 0, "explanation": "Warmup lets Adam's second-moment statistics stabilize before taking full learning-rate steps on deep attention layers."},
            {"id": "m_5", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Gradient Clipping",
             "question": "When training a deep sequence model, you see loss spike abruptly to NaN on one noisy batch. Which optimizer safeguard directly bounds this failure?",
             "options": ["Global gradient norm clipping (e.g. clip_grad_norm_ at 1.0)", "Increasing weight decay to 10.0", "Replacing Softmax with Identity", "Removing validation eval loops"],
             "correct_index": 0, "explanation": "Norm clipping rescales the entire gradient vector when its L2 norm exceeds a threshold, halting exploding gradient steps."},
            {"id": "m_6", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Subword Tokenization",
             "question": "Why do modern LLMs adopt subword tokenization (BPE / WordPiece) instead of pure word-level or byte-level vocabularies?",
             "options": ["Subwords avoid out-of-vocabulary failures on rare words while keeping sequence lengths much shorter than raw bytes", "Word-level tokenizers cannot handle English spaces", "Subwords eliminate attention memory complexity", "Byte-level tokenizers cannot encode UTF-8"],
             "correct_index": 0, "explanation": "Subword units balance compact vocabulary size against sequence length while decomposing unseen compound words gracefully."},
            {"id": "m_7", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "LLM Decoding Controls",
             "question": "How does setting 'top_p = 0.9' (nucleus sampling) differ from fixed 'top_k = 50' during LLM decoding?",
             "options": ["top_p dynamically selects the smallest set of top tokens whose cumulative probability reaches 0.9, shrinking choices when distribution is confident", "top_p forces deterministic greedy decoding at all steps", "top_k adjusts token logits by temperature=0", "top_p truncates total generated tokens to 90 words"],
             "correct_index": 0, "explanation": "Nucleus sampling adapts candidate pool size dynamically to probability concentration rather than keeping a fixed k tail."},
            {"id": "cs_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Core CS: Attention Complexity",
             "question": "Why does standard full self-attention over sequence length L scale as O(L^2) in memory and compute?",
             "options": ["Each of the L query tokens computes attention scores against all L key tokens in an L x L matrix", "Token embeddings double in dimension every layer", "Feed-forward layers require sorting tokens alphabetically", "Tokenizer vocabularies grow quadratically with context"],
             "correct_index": 0, "explanation": "Computing QK^T produces an L x L attention score matrix per head, driving quadratic cost with context length."},
        ]
        hard_mcqs = [
            {"id": "h_1", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "PyTorch Memory & Grad Graph",
             "question": "During a PyTorch training loop, GPU memory climbs monotonically every step until CUDA Out-Of-Memory occurs after epoch 1, even though batch size is constant. Inspecting the loop shows `losses.append(loss)` inside the batch loop without `.item()` or `.detach()`. Why does memory leak?",
             "options": ["`loss` holds a reference to the entire backward computation graph of each batch; keeping `loss` tensors in a list prevents PyTorch from freeing intermediate activations", "Python lists copy GPU tensors onto host swap memory", "Optimizer.zero_grad() deletes model weights unless loss is detached", "CUDA caches every gradient tensor across epochs unless gc.collect() runs per batch"],
             "correct_index": 0, "explanation": "Appending the graph-attached `loss` tensor retains references to intermediate forward activations. Logging `loss.item()` or `loss.detach()` releases the graph after `.backward()`."},
            {"id": "h_2", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "LoRA & Catastrophic Forgetting",
             "question": "Fine-tuning an 8B instruction model on 3,000 JSON extraction pairs causes strong extraction accuracy but breaks general coding and reasoning performance. Switching to LoRA (rank=16) plus mixing 15% replay examples from general tasks recovers both. Why?",
             "options": ["Low-rank parameter updates restrict weight drift to a small subspace while general replay anchors earlier capabilities against catastrophic forgetting", "LoRA automatically increases model depth from 32 to 64 layers", "Replay examples zero out all attention weights during forward passes", "LoRA disables backpropagation through input embeddings cleanly"],
             "correct_index": 0, "explanation": "Updating only small low-rank adapter matrices preserves base pre-trained representations, and replay data prevents distribution collapse."},
            {"id": "h_3", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "RAG Retrieval Failure Modes",
             "question": "A RAG assistant fails on exact SKU lookups like 'Compare return policy for XR-904-B vs XR-904-A'—semantic cosine search retrieves general shipping docs instead of exact product rows. Which architectural fix addresses this directly?",
             "options": ["Combine dense vector search with lexical/BM25 keyword retrieval (hybrid search) and cross-encoder reranking", "Increase vector embedding temperature from 0.2 to 0.9", "Lower chunk overlap from 100 tokens to 0 tokens", "Switch output decoding from JSON to Markdown"],
             "correct_index": 0, "explanation": "Dense embeddings blur alphanumeric SKU codes; hybrid BM25 + dense retrieval with reciprocal rank fusion/reranking captures exact token matches alongside semantics."},
            {"id": "h_4", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "Distributed Training Deadlock",
             "question": "Training with PyTorch DistributedDataParallel (DDP) across 4 GPUs stalls forever after 200 steps on GPU 0 while GPUs 1-3 wait inside `allreduce`, triggered by an input-dependent `if` branch that skips calling part of the model on one GPU. Why does DDP hang?",
             "options": ["DDP's bucket AllReduce expects identical collective communication calls across all ranks; unused parameters without `find_unused_parameters=True` stall synchronization", "NCCL rejects batches where rank 0 has fewer than 64 samples", "PyTorch DataLoader locks CUDA streams across PCIe", "Gradient accumulation forces DDP to skip allreduce on odd epochs"],
             "correct_index": 0, "explanation": "Collective AllReduce requires all ranks to participate in matching parameter buckets; conditional control flow leaving parameters unused on some ranks deadlocks unless flagged or avoided."},
            {"id": "h_5", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "KV Cache Inference Bottleneck",
             "question": "Serving a 70B LLM at concurrency 32 with 16k-token prompts hits VRAM OOM during autoregressive decoding, even though model weights fit cleanly in half precision. Telemetry points to Key-Value cache growth. Which pair of optimizations directly cuts KV cache memory without shrinking context?",
             "options": ["PagedAttention (eliminating contiguous KV fragmentation) and Grouped-Query Attention (GQA) or FP8 KV quantization", "Raising decoding temperature above 1.2 and removing stop sequences", "Disabling KV caching completely while keeping full attention", "Doubling micro-batch gradient accumulation steps during inference"],
             "correct_index": 0, "explanation": "Long multi-tenant generation is memory-bound by per-request KV tensors; PagedAttention avoids over-allocation waste while GQA shares KV heads across query groups."},
            {"id": "h_6", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "Precision vs Recall Calibration",
             "question": "A fraud classifier achieves 99.6% accuracy on an imbalanced dataset where fraud is 0.4% of transactions, yet catches zero fraud cases at threshold 0.50 because predicted probabilities cluster below 0.25. What corrects both training calibration and alerting recall cleanly?",
             "options": ["Evaluate Precision-Recall / PR-AUC, apply class weighting or focal loss plus probability calibration, and tune the alert threshold to the business cost ratio", "Upsample positive labels in both train and held-out test splits equally", "Increase L2 weight decay until all weights approach zero", "Switch from binary log-loss to unweighted accuracy early stopping"],
             "correct_index": 0, "explanation": "Accuracy misleads under extreme skew; optimizing calibrated probabilities and selecting thresholds against PR curves / cost curves restores fraud recall."},
        ]

    elif domain == "Cybersecurity":
        easy_mcqs = [
            {"id": "e_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Authentication Factors",
             "question": "What defines Multi-Factor Authentication (MFA)?",
             "options": ["Requiring two or more distinct factor categories (something you know, have, or are)", "Typing the same password twice", "Requiring uppercase letters in a password", "Logging in from two browser tabs"],
             "correct_index": 0, "explanation": "True MFA combines independent categories: knowledge (password), possession (hardware key/TOTP), or inherence (biometrics)."},
            {"id": "e_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Phishing Mechanics",
             "question": "What characterizes a spear-phishing attack compared to generic spam?",
             "options": ["Targeted deceptive messages tailored to specific individuals or organizations to steal credentials or trigger malware", "Volumetric UDP SYN flooding from botnets", "Physical theft of unencrypted hard drives", "Automated SQL syntax fuzzing"],
             "correct_index": 0, "explanation": "Spear-phishing crafts plausible, targeted pretexts using victim context to harvest credentials or execute payloads."},
            {"id": "e_3", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "TLS Guarantees",
             "question": "What core security guarantees does HTTPS / TLS provide over plaintext HTTP?",
             "options": ["Confidentiality via encryption, tamper detection via integrity checks, and server identity verification", "Immunity to application SQL injection bugs", "Built-in malware removal on client OS", "Zero server CPU overhead"],
             "correct_index": 0, "explanation": "TLS secures transport against passive eavesdropping and active MITM tampering while authenticating server certificates."},
            {"id": "e_4", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Least Privilege",
             "question": "What does the Principle of Least Privilege mandate in IAM design?",
             "options": ["Granting users and service accounts only the minimum permissions required for their exact task", "Giving all engineers admin roles in staging and production", "Sharing a single root SSH key across the team", "Rotating user usernames daily"],
             "correct_index": 0, "explanation": "Least privilege shrinks blast radius if an identity or token is compromised."},
            {"id": "e_5", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Input Validation",
             "question": "Why must untrusted client input be contextually encoded or parameterized before reaching HTML DOM or SQL parsers?",
             "options": ["To prevent user data from being interpreted as executable script or SQL control syntax (XSS/SQLi)", "To reduce JSON response latency", "To normalize Unicode uppercase letters", "To bypass browser CORS checks"],
             "correct_index": 0, "explanation": "Separating data from code prevents injection attacks across SQL, OS commands, and HTML contexts."},
            {"id": "e_6", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Well-Known Ports",
             "question": "Which standard TCP port is registered by IANA for encrypted HTTPS web traffic?",
             "options": ["443", "80", "22", "21"],
             "correct_index": 0, "explanation": "Port 443 is standard for HTTPS, whereas 80 is plaintext HTTP and 22 is SSH."},
            {"id": "e_7", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Firewall Filtering",
             "question": "What is the core function of a stateful network firewall?",
             "options": ["Permitting or dropping packets based on tracked connection state plus IP/port/protocol rules", "Hashing user passwords with bcrypt", "Replacing vulnerable C libraries at runtime", "Compressing HTTP JSON responses"],
             "correct_index": 0, "explanation": "Stateful firewalls track active flows (SYN/ESTABLISHED) alongside security policies to filter traffic."},
            {"id": "e_8", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Symmetric vs Asymmetric",
             "question": "How does Symmetric encryption (e.g. AES-GCM) differ from Asymmetric cryptography (e.g. RSA/ECDH)?",
             "options": ["Symmetric uses one shared secret key for both encryption and decryption; asymmetric uses mathematically linked public/private key pairs", "Symmetric requires no secret keys", "Asymmetric encrypts 100GB video streams faster than AES-NI", "Symmetric cannot authenticate integrity"],
             "correct_index": 0, "explanation": "Symmetric crypto shares one secret for fast bulk encryption; asymmetric pairs facilitate key exchange and signatures."},
            {"id": "e_9", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Password Hashing",
             "question": "Why must user passwords be hashed with salted slow KDFs like Argon2id or bcrypt instead of plain SHA-256?",
             "options": ["Salts defeat precomputed rainbow tables and slow KDFs resist high-speed GPU brute-force cracking", "SHA-256 is reversible via Base64 decoding", "bcrypt outputs constant 8-byte hashes", "Argon2id encrypts passwords so admins can email them back"],
             "correct_index": 0, "explanation": "Fast hashes like SHA-256 allow billions of guesses/sec on GPUs; per-user salts plus memory-hard KDFs slow attackers drastically."},
            {"id": "e_10", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Security Headers",
             "question": "What does enabling HTTP Strict-Transport-Security (HSTS) instruct compliant browsers to do?",
             "options": ["Refuse insecure HTTP connections and automatically upgrade requests for the domain to HTTPS", "Store JWT secrets in localStorage safely", "Block all JavaScript from external CDNs", "Cache private API responses in shared proxies"],
             "correct_index": 0, "explanation": "HSTS prevents SSL-stripping downgrade attacks by enforcing HTTPS-only transport directly inside the browser."},
            {"id": "e_11", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "SSRF Awareness",
             "question": "What does a Server-Side Request Forgery (SSRF) vulnerability enable an attacker to do?",
             "options": ["Coerce the backend server into issuing network requests toward internal metadata services or private LAN endpoints", "Read another user's browser cookies via document.cookie", "Crack TLS private keys using timing differences", "Modify static CSS assets on a CDN"],
             "correct_index": 0, "explanation": "SSRF tricks a server into fetching attacker-controlled URLs, exposing internal IPs like 169.254.169.254."},
            {"id": "cs_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: One-Way Hashes",
             "question": "Why is SHA-256 termed a pre-image resistant ('one-way') hash function?",
             "options": ["It is computationally infeasible to reconstruct the original input solely from its 256-bit digest", "It runs only on read-only hardware registers", "It produces outputs of variable length proportional to input", "It cannot accept binary bytes"],
             "correct_index": 0, "explanation": "Cryptographic hashes map arbitrary inputs to fixed digests without an algebraic inverse."},
            {"id": "cs_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: SSH Port",
             "question": "Which standard TCP port is assigned to SSH remote shell sessions?",
             "options": ["22", "80", "443", "3306"],
             "correct_index": 0, "explanation": "IANA assigns TCP port 22 to Secure Shell (SSH)."},
            {"id": "cs_3_e", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Memory Safety",
             "question": "What runtime risk occurs when a C program writes past the allocated size of a stack buffer without bounds checks?",
             "options": ["Adjacent stack variables or the saved return address can be overwritten, enabling control-flow hijacking", "The C compiler automatically resizes the array onto the heap", "Only heap garbage collection slows down", "TCP sockets switch from port 443 to port 80"],
             "correct_index": 0, "explanation": "Stack buffer overflows corrupt neighboring stack frames and return pointers unless mitigated by bounds checks and stack canaries."},
        ]
        medium_mcqs = [
            {"id": "m_1", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "SQL Injection Defense",
             "question": "Why do Parameterized Queries (Prepared Statements) prevent SQL Injection while string-sanitizing single quotes often fails?",
             "options": ["Prepared statements bind parameters outside SQL parsing so values can never alter the compiled query AST, unlike brittle quote stripping", "Prepared statements encrypt database backups automatically", "String stripping converts integers into UUIDs", "Prepared statements run queries purely in browser JavaScript"],
             "correct_index": 0, "explanation": "Parameterized drivers send SQL structure and parameter literals separately, neutralizing SQL syntax injection across encodings."},
            {"id": "m_2", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "XSS Variants",
             "question": "How does Stored XSS create a wider blast radius than Reflected XSS?",
             "options": ["Stored XSS persists in the backend database and triggers for every user who loads the page without needing a crafted phishing link", "Reflected XSS executes in backend Python workers rather than browsers", "Stored XSS bypasses OS kernel firewalls", "Reflected XSS steals only CSS files"],
             "correct_index": 0, "explanation": "Stored payloads infect persistent pages viewed by normal users (including admins), whereas reflected XSS needs victim click-through."},
            {"id": "m_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "HTTP AuthN vs AuthZ",
             "question": "A logged-in candidate attempts to call 'GET /api/recruiter/export-all' with a valid Bearer JWT and receives HTTP 403. Why 403 rather than 401?",
             "options": ["401 means missing or invalid authentication identity; 403 means identity was verified but lacks permission for the resource", "403 triggers automatic JWT token refresh in browsers", "401 is reserved strictly for CORS preflight requests", "403 indicates database maintenance mode"],
             "correct_index": 0, "explanation": "401 Unauthorized = unauthenticated; 403 Forbidden = authenticated identity is unauthorized for that action."},
            {"id": "m_4", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "JWT Verification",
             "question": "What happens if a candidate decodes a Base64-encoded HS256 JWT, modifies 'role: candidate' to 'role: admin', re-encodes it, and sends it to a properly configured API?",
             "options": ["HMAC signature verification over header.payload fails against the server secret key, so the server rejects the token with 401", "The server reads the Base64 payload first and grants admin access", "Browsers block modifying JSON in JavaScript", "HS256 encrypts the payload with the user's password"],
             "correct_index": 0, "explanation": "JWT payloads are Base64URL-encoded (readable) but integrity-protected; tampering invalidates the cryptographic signature."},
            {"id": "m_5", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "CSRF Protections",
             "question": "How does setting 'SameSite=Lax' or 'SameSite=Strict' on session cookies mitigate Cross-Site Request Forgery (CSRF)?",
             "options": ["It withholds session cookies from cross-origin background/form state-changing POST requests initiated by malicious sites", "It hashes cookies with SHA-256 on every request", "It prevents same-origin XSS scripts from reading DOM nodes", "It enforces HTTP Basic Auth dialogs"],
             "correct_index": 0, "explanation": "Withholding cookies on cross-site unsafe requests breaks third-party forged POST submissions."},
            {"id": "m_6", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Zero Trust Model",
             "question": "In a Zero Trust internal microservices architecture, why is mutual TLS (mTLS) enforced between internal pods on a private VPC?",
             "options": ["Network location inside the VPC is not trusted; every east-west service call is mutually authenticated and encrypted", "Private VPCs cannot route unencrypted TCP traffic", "mTLS eliminates the need for application authorization checks", "mTLS doubles PostgreSQL query caching"],
             "correct_index": 0, "explanation": "Zero Trust eliminates implicit perimeter trust by verifying identity and encrypting every east-west hop."},
            {"id": "m_7", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "CVSS & Triage",
             "question": "Two libraries carry CVE alerts rated CVSS 9.8 and 7.5. Under limited patching capacity, why should reachability / exposure determine urgency alongside CVSS?",
             "options": ["An unauthenticated internet-facing 7.5 flaw in an active code path poses higher immediate exploit risk than a 9.8 flaw inside unreachable dev-only code", "CVSS 9.8 only scores denial-of-service on mobile browsers", "Unreachable CVEs automatically patch themselves at runtime", "Low-severity CVEs always become RCEs within 24 hours"],
             "correct_index": 0, "explanation": "Risk combines severity with exposure and exploitability; reachable external attack surfaces take priority over unexposed dead code."},
            {"id": "cs_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Core CS: TCP Handshake",
             "question": "Why does a SYN flood attack exhaust server resources during the TCP 3-way handshake (SYN -> SYN-ACK -> ACK)?",
             "options": ["Sending spoofed SYN packets without completing ACK leaves thousands of half-open connections in the server's SYN backlog", "SYN packets execute remote shell scripts before TLS completes", "Servers broadcast SYN-ACK packets to every subnet host", "Clients close sockets before receiving FIN packets"],
             "correct_index": 0, "explanation": "Uncompleted half-open handshakes fill the bounded SYN queue unless mitigated via SYN cookies or edge rate limiting."},
        ]
        hard_mcqs = [
            {"id": "h_1", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "JWT Algorithm Confusion",
             "question": "An audit finds an auth helper calling `jwt.decode(token, verify_key)` where `verify_key` is a public RSA PEM string and `algorithms` is omitted or accepts both `RS256` and `HS256`. How can an attacker forge an admin token?",
             "options": ["Sign a forged `{\"role\":\"admin\"}` payload using HS256 with the publicly known RSA public key bytes as the symmetric HMAC secret", "Replace the token signature with an empty string while keeping RS256", "Flip the `exp` claim bits without re-signing", "Send the token over HTTP instead of HTTPS"],
             "correct_index": 0, "explanation": "When a verifier lets the unverified token header pick HS256 while passing the public RSA key as verification material, an attacker signs HMAC using that public key."},
            {"id": "h_2", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "SSRF Cloud Metadata Defense",
             "question": "A webhook feature validates that user URLs don't contain '169.254.169.254' or 'localhost' by string check before fetching via `requests.get(url)`. How can an attacker still reach AWS IMDSv1, and what defense blocks it?",
             "options": ["Attacker uses DNS rebinding, hex/octal IP encoding, or HTTP 302 redirects to 169.254.169.254; enforce IMDSv2 (session token PUT) plus egress IP checks after DNS resolution and disabled redirects", "HTTPS strips internal IP headers automatically", "Block port 443 on external webhooks while allowing port 80", "Use URL base64 decoding inside the backend proxy"],
             "correct_index": 0, "explanation": "String denylists fail against redirects, decimal/IPv6-mapped IPs, and DNS rebinding. Enforcing IMDSv2 plus post-resolution IP validation stops metadata theft."},
            {"id": "h_3", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "Session Security & XSS",
             "question": "Incident telemetry shows an attacker executed XSS on a frontend subdomain and called `fetch('/api/account/reset-email', {credentials:'include'})` even though the session cookie had `HttpOnly; Secure; SameSite=Strict`. Why didn't `HttpOnly` prevent the account takeover?",
             "options": ["`HttpOnly` blocks `document.cookie` exfiltration, NOT authenticated same-site `fetch()` calls triggered by the injected JS inside the victim's own browser", "`SameSite=Strict` disables `HttpOnly` on TLS 1.3 connections", "Subdomain cookies automatically decrypt on XSS load", "`Secure` cookies transmit unencrypted over Fetch API"],
             "correct_index": 0, "explanation": "XSS runs with the origin's ambient authority: the browser still attaches HttpOnly cookies to same-origin/same-site requests. Fix XSS, enforce CSP, and require step-up auth for sensitive mutations."},
            {"id": "h_4", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "IDOR vs Auth Failure",
             "question": "Logs show user `cand_102` sent `GET /api/applications/89651de1.../report` with a valid JWT and got HTTP 200 containing another candidate's scorecard, because the handler only checked `Depends(get_current_user)` without `.eq('candidate_id', current_user.id)`. Which vulnerability class and fix apply?",
             "options": ["Broken Object Level Authorization (BOLA/IDOR): enforce ownership or recruiter-role authorization against the resource owner inside every endpoint", "Reflected XSS: escape HTML characters in the JSON response", "Clickjacking: add X-Frame-Options: DENY", "Padding Oracle: migrate JWT signing from RS256 to ES256"],
             "correct_index": 0, "explanation": "Authentication proved who the caller was (`cand_102`), not whether they owned object `89651de1`. Every object lookup must verify caller ownership/role."},
            {"id": "h_5", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "Container Breakout Risk",
             "question": "A CI build runner executes untrusted candidate code inside Docker launched with `--privileged` and `-v /var/run/docker.sock:/var/run/docker.sock` so builds are fast. Why is `--cap-drop=ALL --network=none --read-only` required instead?",
             "options": ["Both `--privileged` and mounting `docker.sock` allow a container process to mount host disks or spawn root host containers, yielding immediate host root takeover", "Docker refuses to execute Python scripts without `docker.sock`", "`--privileged` encrypts stderr logs on exit", "`--read-only` disables network sockets cleanly"],
             "correct_index": 0, "explanation": "Access to `--privileged` devices or the Docker daemon socket equals full root control of the host OS. Untrusted execution requires unprivileged, network-isolated, cap-dropped containers."},
            {"id": "h_6", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "SSRF Cloud Metadata Defense",
             "question": "A webhook preview endpoint fetches candidate-supplied HTTPS URLs on the server. Checking only that the hostname is not `'localhost'` still lets an attacker reach cloud instance credentials at `169.254.169.254` via decimal/DNS-rebind IPs. What defense blocks this SSRF path reliably?",
             "options": ["Resolve DNS in the fetcher, block loopback/link-local/private CIDR ranges on the resolved socket IP (including redirects), and enforce IMDSv2/egress firewall rules", "Base64-encode the URL string before passing it to `requests.get()`", "Allow HTTP redirects up to depth 10 so cloud firewalls catch loops", "Reject query strings containing `=` characters via regex"],
             "correct_index": 0, "explanation": "Hostname blacklists fail against IP encodings, redirects, and DNS rebinding. Validating the connected IP range + disabling/re-checking redirects + egress/IMDSv2 stops metadata theft."},
        ]

    else:
        # Full Stack Development
        easy_mcqs = [
            {"id": "e_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "JavaScript Array Map",
             "question": "In JavaScript, what does 'Array.prototype.map()' return?",
             "options": ["A new array populated with the results of calling a callback function on every element of the original array", "The integer length of the array", "The mutated original array with undefined elements dropped", "A boolean indicating if any element matched"],
             "correct_index": 0, "explanation": "map() transforms each item without mutating the source array and returns a new equal-length array."},
            {"id": "e_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "JavaScript Equality",
             "question": "In JavaScript, how does strict equality (===) differ from loose equality (==)?",
             "options": ["Strict equality compares both value and type without implicit type coercion", "Loose equality checks memory pointers only", "Strict equality converts strings to numbers before comparing", "Both behave identically for null and undefined"],
             "correct_index": 0, "explanation": "=== avoids surprising coercion rules (such as '' == 0 evaluating true) by requiring matching types and values."},
            {"id": "e_3", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "CSS Flexbox",
             "question": "In CSS Flexbox, which property aligns flex items along the primary main axis?",
             "options": ["justify-content", "align-items", "flex-direction", "align-self"],
             "correct_index": 0, "explanation": "justify-content distributes space along the main axis, whereas align-items aligns items on the cross axis."},
            {"id": "e_4", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "HTTP Creation Status",
             "question": "Which HTTP status code specifically indicates that a POST request succeeded and created a new server resource?",
             "options": ["201 Created", "200 OK", "204 No Content", "304 Not Modified"],
             "correct_index": 0, "explanation": "HTTP 201 Created signals successful creation of a new resource, often paired with a Location header."},
            {"id": "e_5", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "JavaScript Scoping",
             "question": "What is the scoping difference between 'let'/'const' and 'var' in modern JavaScript?",
             "options": ["'let' and 'const' are block-scoped, whereas 'var' is function-scoped (or global) and hoisted with undefined", "'var' is strictly block-scoped", "'const' arrays cannot have elements pushed", "'let' declarations hoist as active closures globally"],
             "correct_index": 0, "explanation": "Block-scoped 'let'/'const' stay bounded inside `{ ... }` blocks and Temporal Dead Zones, avoiding var hoisting bugs."},
            {"id": "e_6", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Semantic HTML",
             "question": "Why are semantic HTML elements such as '<nav>', '<main>', and '<button>' preferred over styled '<div>' tags?",
             "options": ["They give assistive screen readers, keyboard navigation, and search engines built-in accessibility roles and semantics", "Browsers cannot apply Flexbox to <div> elements", "<div> elements bypass CSS specificity", "Semantic tags automatically minify JavaScript"],
             "correct_index": 0, "explanation": "Native semantic elements provide keyboard focus, ARIA landmarks, and SEO structure automatically."},
            {"id": "e_7", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "HTTP GET vs POST",
             "question": "What is the primary semantic difference between HTTP GET and HTTP POST?",
             "options": ["GET is safe/idempotent for retrieving data via URL params; POST submits request body payloads to create or mutate server state", "GET supports multipart binary uploads in URLs safely", "POST responses cannot carry JSON", "GET encrypts payloads automatically without TLS"],
             "correct_index": 0, "explanation": "GET requests should be side-effect-free and cacheable; POST creates resources or triggers non-idempotent state changes."},
            {"id": "e_8", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "JSON Deserialization",
             "question": "In JavaScript, which standard method parses a JSON-formatted string into an object?",
             "options": ["JSON.parse()", "JSON.stringify()", "JSON.decode()", "Object.fromEntries()"],
             "correct_index": 0, "explanation": "JSON.parse() converts valid JSON text into JavaScript objects or arrays."},
            {"id": "e_9", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "React List Keys",
             "question": "Why does React warn when rendering an array of dynamic items without unique, stable 'key' props?",
             "options": ["Stable keys let React's reconciliation match reordered, inserted, or deleted list items without corrupting component state", "React fails to compile JSX without numeric array keys", "Missing keys disable CSS Grid layouts", "Keys encrypt component props in memory"],
             "correct_index": 0, "explanation": "Keys identify element identity across renders so React preserves DOM nodes and child state correctly on reorder/insert."},
            {"id": "e_10", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Event Propagation",
             "question": "In browser DOM event handling, what does calling 'event.stopPropagation()' inside a child click handler do?",
             "options": ["Stops the event from bubbling up to trigger parent ancestor click handlers", "Cancels default anchor link navigation instead of parent bubbling", "Removes the DOM node from the document", "Blocks CSS hover transitions permanently"],
             "correct_index": 0, "explanation": "stopPropagation halts further capture/bubble traversal to ancestors; preventDefault cancels default browser behavior."},
            {"id": "e_11", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "PostgreSQL Indexes",
             "question": "Why do primary keys and foreign keys frequently use indexes in PostgreSQL API backends?",
             "options": ["Indexes let lookups and joins locate matching rows in logarithmic time instead of full sequential table scans", "Indexes automatically convert SQL queries into GraphQL", "PostgreSQL rejects JOIN queries without foreign-key indexes", "Indexes compress HTTP response headers"],
             "correct_index": 0, "explanation": "B-tree indexes turn O(N) full-table scans into fast tree traversals for point lookups and joins."},
            {"id": "cs_1", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Hash Map Complexity",
             "question": "What is the average time complexity for key lookups in a well-sized Hash Table?",
             "options": ["O(1)", "O(log N)", "O(N)", "O(N^2)"],
             "correct_index": 0, "explanation": "Hash maps compute bucket addresses in constant O(1) expected time."},
            {"id": "cs_2", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Queue vs Stack",
             "question": "How does the retrieval order of a Queue differ from that of a Stack?",
             "options": ["A Queue is FIFO (First-In, First-Out); a Stack is LIFO (Last-In, First-Out)", "A Queue is LIFO; a Stack is FIFO", "Stacks forbid removing the newest item", "Queues only hold strings"],
             "correct_index": 0, "explanation": "Queue dequeues oldest insertions (FIFO); Stack pops the most recent push (LIFO)."},
            {"id": "cs_3_e", "type": "mcq", "difficulty": "easy", "points": 3, "topic": "Core CS: Race Conditions",
             "question": "What causes a read-modify-write race condition when two API requests increment the same database counter without locking or atomic SQL?",
             "options": ["Both requests read the same stale count and write back count+1, silently losing one increment", "Database transactions execute backwards alphabetically", "HTTP POST requests become GET requests on retry", "TCP merges both JSON bodies into one string"],
             "correct_index": 0, "explanation": "Concurrent non-atomic reads see the same old value and overwrite each other unless guarded with atomic `SET col = col + 1` or row locks."},
        ]
        medium_mcqs = [
            {"id": "m_1", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "React Effect Dependencies",
             "question": "In React, why should reactive state or props read inside 'useEffect' be declared in its dependency array?",
             "options": ["Omitting them traps old values inside stale closures from an earlier render instead of re-running with current state", "React strips comments from effects with empty arrays", "React crashes at build time whenever state appears inside useEffect", "Dependency arrays force synchronous blocking DOM painting"],
             "correct_index": 0, "explanation": "Without accurate dependencies, callbacks inside useEffect keep closing over outdated render snapshots."},
            {"id": "m_2", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Async Error Handling",
             "question": "How should an unhandled Promise rejection inside an 'async' API handler be caught cleanly?",
             "options": ["Wrap the awaited Promise inside a 'try { await ... } catch (err) { ... }' block", "Read 'window.onerror' right after calling the async function", "Return false inside the Promise executor", "Wrap the async call in 'JSON.stringify()'"],
             "correct_index": 0, "explanation": "Rejected awaited Promises throw inside async functions cleanly into standard try/catch blocks."},
            {"id": "m_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "REST Validation Semantics",
             "question": "When an API client sends JSON with a missing required field or wrong field type, which HTTP status semantics are standard?",
             "options": ["400 Bad Request or 422 Unprocessable Entity with clear field error details", "500 Internal Server Error", "200 OK with `{ok: false}`", "404 Not Found"],
             "correct_index": 0, "explanation": "400/422 distinguishes malformed or invalid client payloads from 5xx server faults."},
            {"id": "m_4", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "SQL Join Semantics",
             "question": "When querying `applications` joined with optional `interviews`, why does LEFT JOIN behave differently from INNER JOIN?",
             "options": ["LEFT JOIN preserves every application row (filling interview columns with NULL when absent), whereas INNER JOIN drops applications lacking interviews", "INNER JOIN deletes unmatched interview rows from disk", "LEFT JOIN sorts interview timestamps ascending automatically", "INNER JOIN only works on composite primary keys"],
             "correct_index": 0, "explanation": "INNER JOIN keeps only matched pairs; LEFT JOIN retains every left-table record regardless of match."},
            {"id": "m_5", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Client Storage Choices",
             "question": "How does HTML5 'localStorage' differ from 'HttpOnly' Cookies for session management?",
             "options": ["localStorage stays client-only and is vulnerable to XSS JS access, whereas HttpOnly cookies travel automatically with matching requests and cannot be read by JS", "localStorage expires immediately when a tab closes", "HttpOnly cookies can hold 100MB binary videos", "localStorage is encrypted per domain using TLS private keys"],
             "correct_index": 0, "explanation": "JavaScript can read localStorage directly (creating XSS token theft exposure), whereas HttpOnly cookies stay inaccessible to DOM scripts."},
            {"id": "m_6", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "CORS Preflight",
             "question": "Why does a browser send an HTTP OPTIONS preflight before a cross-origin POST with `Authorization: Bearer ...` and `Content-Type: application/json`?",
             "options": ["Both Authorization headers and application/json trigger a CORS preflight to verify the server explicitly allows the method and headers", "Browsers send OPTIONS whenever GET URLs exceed 64 bytes", "React Router requires OPTIONS to prefetch pages", "HTTPS handshakes fail unless OPTIONS runs first"],
             "correct_index": 0, "explanation": "Non-simple headers and JSON content types require a CORS OPTIONS preflight returning matching Allow-Origin/Headers/Methods."},
            {"id": "m_7", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "React State Architecture",
             "question": "In React UI design, what problem does 'Lifting State Up' solve?",
             "options": ["Keeping two sibling components synchronized via a shared single source of truth held in their nearest common parent", "Persisting browser form drafts directly to PostgreSQL", "Eliminating the need for props on child components", "Skipping virtual DOM reconciliation during scroll events"],
             "correct_index": 0, "explanation": "Moving shared mutable state to a common parent lets siblings read consistent values and emit updates cleanly via callbacks."},
            {"id": "cs_3", "type": "mcq", "difficulty": "medium", "points": 5, "topic": "Core CS: HTTP Statelessness",
             "question": "Why does stateless HTTP server design make horizontal scaling behind a load balancer straightforward?",
             "options": ["When requests carry self-contained tokens or read shared session stores instead of local RAM state, any backend replica can serve any request", "HTTP servers reject concurrent TCP connections above 10", "Load balancers translate GET into WebSockets automatically", "Stateless protocols cache every POST mutation permanently"],
             "correct_index": 0, "explanation": "Because individual instances hold no per-client session affinity in memory, traffic distributes freely across replicas."},
        ]
        hard_mcqs = [
            {"id": "h_1", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "React Stale Search Race",
             "question": "In an autocomplete component, typing 'react' triggers async fetches for `'re'` (takes 800ms) and `'react'` (takes 120ms). Users intermittently see results for `'re'` overwrite `'react'`. Which fix prevents stale out-of-order responses cleanly?",
             "options": ["Attach an `AbortController` (or ignore flag) in `useEffect` cleanup so earlier in-flight fetches abort or never call `setResults` after unmount/query change", "Wrap `setResults` in `setTimeout(..., 0)` so React batches the second render", "Move the `fetch()` call inside a `useMemo` hook with `[query]`", "Increase HTTP keepalive timeout on the FastAPI server"],
             "correct_index": 0, "explanation": "Network requests resolve out of order; aborting superseded requests with `AbortController` or checking a cleanup `cancelled` flag drops stale responses cleanly."},
            {"id": "h_2", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "Event Loop Starvation",
             "question": "A FastAPI `async def upload_audio()` endpoint calls synchronous `time.sleep(2)` and CPU-heavy `hashlib.pbkdf2_hmac(..., 500_000)` directly on the async route. Monitoring shows unrelated `GET /health` requests hanging for seconds under just 5 uploads. Why?",
             "options": ["Blocking synchronous sleep/CPU work inside `async def` stalls the single asyncio event loop thread, freezing all concurrent coroutines", "Uvicorn creates 1,000 OS threads per `async def` call until memory runs out", "FastAPI holds an exclusive global write lock across all GET routes whenever a POST runs", "`hashlib` disables HTTP/1.1 keepalive sockets globally"],
             "correct_index": 0, "explanation": "All coroutines share one asyncio event loop thread; blocking calls must run in thread/process executors (`run_in_threadpool` or sync `def` route)."},
            {"id": "h_3", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "Backend N+1 Query Spike",
             "question": "Recruiter dashboard `GET /applications` takes 4.8s once 200 candidates apply. SQL logs show 1 query loading 200 applications followed by 200 separate `SELECT * FROM application_rounds WHERE application_id = $1` queries inside a Python loop. How do you cut latency cleanly?",
             "options": ["Batch-fetch all rounds with a single `IN` / `JOIN` query (`WHERE application_id IN (...)`) and index them in a dict by `application_id`", "Wrap each per-candidate loop query inside `asyncio.sleep(0)`", "Increase Gunicorn worker timeout from 30s to 120s", "Move the per-row SQL loop onto React's `useEffect` hook"],
             "correct_index": 0, "explanation": "That is a classic N+1 query pattern; replacing 200 network round-trips with one batched `IN (...)` or `JOIN` query drops latency dramatically."},
            {"id": "h_4", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "JSONB Lost Update Race",
             "question": "Two background workers update different keys inside the same PostgreSQL `details` JSONB column concurrently via Python read-modify-write (`details = row['details']; details[k] = v; UPDATE ... SET details = details`). One key intermittently disappears. Which database fix guarantees no lost updates?",
             "options": ["Perform an atomic server-side JSONB merge in PostgreSQL (`details = COALESCE(details, '{}'::jsonb) || $patch`) or lock with `SELECT ... FOR UPDATE` inside a transaction", "Add a 500ms sleep in Python before executing `UPDATE`", "Store `details` as serialized TEXT instead of JSONB", "Switch client retries from 1 to 5 in JavaScript"],
             "correct_index": 0, "explanation": "Client-side read-modify-write creates lost updates under concurrency; Postgres atomic `||` or row-level locking serializes mutations cleanly."},
            {"id": "h_5", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "React Effect Infinite Loop",
             "question": "After adding `const filters = { status, round }; useEffect(() => { fetchApps(filters); }, [filters]);` to a dashboard, the browser enters an infinite re-render/fetch storm. Why, and what fixes it?",
             "options": ["`filters` is reallocated as a new object reference on every render so `Object.is` fails `[filters]`; list primitive values `[status, round]` or wrap `filters` in `useMemo`", "`useEffect` triggers twice unconditionally in production builds whenever objects have two keys", "`fetchApps` mutates React props directly inside JSON.parse", "Primitive strings fail reference equality across React 18 renders"],
             "correct_index": 0, "explanation": "Object literals allocate fresh references every render, re-triggering `[filters]` effects if `fetchApps` updates state. Depend on primitives `[status, round]` cleanly."},
            {"id": "h_6", "type": "mcq", "difficulty": "hard", "points": 5, "topic": "Optimistic Rollback & Idempotency",
             "question": "A form retries `POST /payments` automatically on 504 Gateway Timeout, charging customers twice when the server actually committed the first request right before the proxy timed out. What pair prevents double charges cleanly?",
             "options": ["Require a client-generated `Idempotency-Key` persisted with a unique constraint in the payment transaction alongside returning the stored result on retry", "Increase browser `fetch` timeout to 5 minutes and remove all server transactions", "Switch `POST` to `GET` with query parameters so browsers cache responses", "Disable proxy timeouts at the TLS termination layer"],
             "correct_index": 0, "explanation": "Safe client retries require an atomic server-side idempotency key so duplicate network submissions replay the committed outcome instead of creating a second charge."},
        ]

    return easy_mcqs, medium_mcqs, hard_mcqs


def _shuffle_mcq_options_with_rng(mcq: dict, rnd: random.Random) -> dict:
    opts = list(mcq["options"])
    orig_correct = opts[mcq["correct_index"]]
    rnd.shuffle(opts)
    mcq_copy = dict(mcq)
    mcq_copy["options"] = opts
    mcq_copy["correct_index"] = opts.index(orig_correct)
    return mcq_copy


def _normalize_bank_stem(stem: str | None) -> str:
    text = str(stem or "").strip()
    if text.startswith("["):
        text = re.sub(r"^\[[^\]]+\]\s*", "", text)
    return text.strip().lower()


def _prioritize_unseen_bank_items(
    pool: list[dict],
    prior_stems: list[str] | None,
    rnd: random.Random,
) -> list[dict]:
    items = [dict(q) for q in pool]
    rnd.shuffle(items)
    if not prior_stems:
        return items
    seen = {
        _normalize_bank_stem(stem)
        for stem in prior_stems
        if _normalize_bank_stem(stem)
    }
    unseen = [
        q
        for q in items
        if _normalize_bank_stem(q.get("question")) not in seen
    ]
    already_seen = [
        q
        for q in items
        if _normalize_bank_stem(q.get("question")) in seen
    ]
    return unseen + already_seen


def _get_fallback_question_pool(
    role_slug: str | None,
    role_title: str | None,
    candidate_seed: str = "",
    prior_stems: list[str] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Returns the full pre-audited role bank pool with randomized ordering and shuffled options."""
    domain = _resolve_bank_domain(role_slug, role_title)
    easy_mcqs, medium_mcqs, hard_mcqs = _raw_domain_mcq_pools(domain)
    coding_problems = _build_role_coding_problems(domain)
    rnd = random.SystemRandom()

    easy_ordered = _prioritize_unseen_bank_items(easy_mcqs, prior_stems, rnd)
    med_ordered = _prioritize_unseen_bank_items(medium_mcqs, prior_stems, rnd)
    hard_ordered = _prioritize_unseen_bank_items(hard_mcqs, prior_stems, rnd)

    all_mcqs: list[dict] = []
    for q in easy_ordered:
        q["difficulty"] = "easy"
        q["points"] = 3
        all_mcqs.append(_shuffle_mcq_options_with_rng(q, rnd))
    for q in med_ordered:
        q["difficulty"] = "medium"
        q["points"] = 5
        all_mcqs.append(_shuffle_mcq_options_with_rng(q, rnd))
    for q in hard_ordered:
        q["difficulty"] = "hard"
        q["points"] = 5
        all_mcqs.append(_shuffle_mcq_options_with_rng(q, rnd))

    return all_mcqs, coding_problems


def _get_fallback_questions(
    role_slug: str | None,
    role_title: str | None,
    candidate_seed: str = "",
    prior_stems: list[str] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Returns 18 randomized pre-audited MCQs (10 Easy, 5 Medium, 3 Hard) and 2 coding problems.

    Every slot matches its genuine authored difficulty tier; medium items are
    never relabelled or promoted to fill hard slots.
    """
    pool_mcqs, coding_problems = _get_fallback_question_pool(
        role_slug,
        role_title,
        candidate_seed=candidate_seed,
        prior_stems=prior_stems,
    )
    easy = [q for q in pool_mcqs if q.get("difficulty") == "easy"][:10]
    medium = [q for q in pool_mcqs if q.get("difficulty") == "medium"][:5]
    hard = [q for q in pool_mcqs if q.get("difficulty") == "hard"][:3]
    return easy + medium + hard, coding_problems


def _generate_bank_questions(role_title: str | None, candidate_seed: str = "") -> tuple[list[dict], list[dict]]:
    """Returns 18 randomized pre-audited bank MCQs (10 Easy, 5 Medium, 3 Hard) and 2 coding problems."""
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
    carryover_state: dict | None = None,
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
            fallback_mcq_provider=_get_fallback_question_pool,
            fallback_coding_provider=_build_role_coding_problems,
            candidate_name=candidate_name,
            prior_question_stems=_prior_question_stems_for_role(application_id),
            **({"carryover_state": carryover_state} if carryover_state else {}),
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


def _build_or_load_assessment_package(
    application: dict,
    role: dict,
    carryover_state: dict | None = None,
) -> dict:
    """Serializes package generation per application, then builds or loads it."""
    application_id = application["id"]
    with _package_lock_for(application_id):
        return _build_or_load_assessment_package_locked(
            application,
            role,
            **({"carryover_state": carryover_state} if carryover_state else {}),
        )


def _build_or_load_assessment_package_locked(
    application: dict,
    role: dict,
    carryover_state: dict | None = None,
) -> dict:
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
            not bool(existing_details.get("preaudited_bank_fallback"))
            and (
                existing_details.get("source") not in {"gemini_dynamic", "mixed"}
                or not _package_has_llm_mcqs(existing_details)
            )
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
        candidate_name=application.get("candidate_name", ""),
        **({"carryover_state": carryover_state} if carryover_state else {}),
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
        "preaudited_bank_fallback": bool(audit_meta.get("preaudited_bank_fallback")),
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


def _package_is_ready_and_trusted(details: dict | None) -> bool:
    """True when a stored ready package came from gated LLM or pre-audited bank fallback."""
    details = details or {}
    return _package_has_llm_mcqs(details) or bool(details.get("preaudited_bank_fallback"))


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
        # either LLM-generated MCQs or a pre-audited randomized bank fallback.
        if (
            details.get("questions")
            and details.get("solutions")
            and details.get("generation_status") == "ready"
            and _package_is_ready_and_trusted(details)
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
            and _package_is_ready_and_trusted(details)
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

        last_generation_err: AssessmentGenerationError | None = None
        last_unexpected_err: Exception | None = None
        built_package: dict | None = None
        carryover_state: dict | None = None
        for attempt_num in range(1, PREGENERATION_MAX_ATTEMPTS + 1):
            try:
                built_package = _build_or_load_assessment_package(
                    application,
                    role,
                    **({"carryover_state": carryover_state} if carryover_state else {}),
                )
                logger.info(
                    "[QUIZ-QUEUE] Successfully pre-generated assessment for app %s on attempt %d/%d (Status: READY)",
                    application_id,
                    attempt_num,
                    PREGENERATION_MAX_ATTEMPTS,
                )
                last_generation_err = None
                last_unexpected_err = None
                break
            except CodeExecutionDisabled:
                raise
            except AssessmentGenerationError as exc:
                last_generation_err = exc
                partial = getattr(exc, "partial_state", None)
                if isinstance(partial, dict) and (
                    partial.get("accepted_mcqs_by_slot") or partial.get("raw_coding")
                ):
                    carryover_state = partial
                if attempt_num < PREGENERATION_MAX_ATTEMPTS:
                    logger.warning(
                        "[QUIZ-QUEUE] Pre-generation attempt %d/%d failed for app %s (%s); retrying in the background...",
                        attempt_num,
                        PREGENERATION_MAX_ATTEMPTS,
                        application_id,
                        exc,
                    )
                    if PREGENERATION_RETRY_DELAY_SECONDS > 0:
                        time.sleep(PREGENERATION_RETRY_DELAY_SECONDS)
            except Exception as exc:
                last_unexpected_err = exc
                if attempt_num < PREGENERATION_MAX_ATTEMPTS:
                    logger.warning(
                        "[QUIZ-QUEUE] Unexpected pre-generation error on attempt %d/%d for app %s (%s); retrying in the background...",
                        attempt_num,
                        PREGENERATION_MAX_ATTEMPTS,
                        application_id,
                        exc,
                    )
                    if PREGENERATION_RETRY_DELAY_SECONDS > 0:
                        time.sleep(PREGENERATION_RETRY_DELAY_SECONDS)

        if last_generation_err is not None:
            raise last_generation_err
        if last_unexpected_err is not None:
            raise last_unexpected_err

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
            built_details = (
                ((built_package or {}).get("round") or {}).get("details")
                if isinstance(built_package, dict)
                else None
            ) or {}
            ready_expires_at = (
                built_details.get("expires_at")
                or (built_package.get("expires_at") if isinstance(built_package, dict) else None)
                or details.get("expires_at")
                or ""
            )
            if not ready_expires_at:
                try:
                    fresh_round = (
                        get_supabase()
                        .table("application_rounds")
                        .select("details")
                        .eq("application_id", application_id)
                        .eq("round_number", 2)
                        .execute()
                    )
                    if fresh_round.data:
                        ready_expires_at = ((fresh_round.data[0].get("details") or {}).get("expires_at")) or ""
                except Exception as fetch_exp_err:
                    logger.debug("[QUIZ-QUEUE] Could not reload Round 2 expires_at for app %s: %s", application_id, fetch_exp_err)
            if candidate_profile and candidate_profile.get("email"):
                send_round2_invitation_email(
                    candidate_email=candidate_profile["email"],
                    candidate_name=candidate_profile.get("full_name") or "Candidate",
                    role_title=role.get("title") if role else "Technical Role",
                    application_id=application_id,
                    expires_at=ready_expires_at,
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
    timing = _assessment_timing(details, existing_round)
    is_expired = bool(timing["is_expired"])

    if not is_completed and timing["is_started"] and timing["is_expired"]:
        existing_round, details = _finalize_expired_round2_attempt(
            application_id,
            existing_round,
            details,
            application=application,
        )
        is_completed = True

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
        "generation_retry_after_seconds": (
            _generation_retry_remaining_seconds(details)
            if gen_status == "generation_failed"
            else 0
        ),
        "is_ready": (gen_status == "ready" and has_questions) or is_completed,
        "is_completed": is_completed,
        "is_expired": is_expired,
        "score": existing_round.get("score") if existing_round else None,
        "total_questions": len(details.get("questions") or []),
    }


def _finalize_expired_round2_attempt(
    application_id: str,
    existing_round: dict | None,
    details: dict | None,
    *,
    application: dict | None = None,
) -> tuple[dict, dict]:
    """Auto-finalizes an expired unsubmitted Round 2 attempt as Failed / score 0 (R2-09)."""
    details_copy = dict(details or {})
    if existing_round and _round_completed(existing_round, details_copy):
        return existing_round, details_copy

    timing = _assessment_timing(details_copy, existing_round)
    if not (timing["is_started"] and timing["is_expired"]):
        return existing_round or {}, details_copy

    questions = details_copy.get("questions") or []
    total_points = 0.0
    for q in questions:
        if isinstance(q, dict):
            try:
                total_points += float(q.get("points", 2))
            except (TypeError, ValueError):
                total_points += 2.0

    now_iso = datetime.now(timezone.utc).isoformat()
    pkg_id = _ensure_package_id(details_copy)
    details_copy.update(
        {
            "completed_at": now_iso,
            "evaluation_status": "completed",
            "expired_auto_submitted": True,
            "submission_reason": "window_expired",
            "scored_package_id": pkg_id,
            "round_status": "Failed",
            "passed": False,
            "review_needed": False,
            "in_progress": False,
            "decision_label": "Failed",
            "score": 0.0,
            "total_points": total_points,
            "earned_points": 0.0,
        }
    )
    round2_payload = {
        "round_status": "Failed",
        "score": 0.0,
        "completed_at": now_iso,
        "details": details_copy,
    }
    app_patch = {
        "decision_status": "Rejected",
        "current_stage": "Closed",
        "current_round_number": 2,
    }
    candidate_id = (application or {}).get("candidate_id") or ""
    event = {
        "application_id": application_id,
        "event_type": "round_2_expired",
        "actor_role": "system",
        "metadata": {
            "score": 0.0,
            "reason": "window_expired",
            "package_id": pkg_id,
        },
    }
    _persist_round2_submission(
        get_supabase(),
        application_id=application_id,
        candidate_id=candidate_id,
        round2_payload=round2_payload,
        application_patch=app_patch,
        round3_payload=None,
        events=[event],
    )
    try:
        invalidate_application_list_cache()
    except Exception:
        pass
    finalized_round = dict(existing_round or {})
    finalized_round.update(round2_payload)
    return finalized_round, details_copy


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


def _round2_idempotent_response(
    application_id: str,
    existing_round: dict,
) -> dict:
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

    with _package_lock_for(application_id):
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
            "generation_retry_after_seconds": (
                _generation_retry_remaining_seconds(existing_details)
                if gen_status == "generation_failed"
                else 0
            ),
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

    # If round is already submitted/finalized (or expired unsubmitted), finalize and return completed state
    is_already_completed = _round_completed(existing_round, existing_details)
    if not is_already_completed and timing["is_started"] and timing["is_expired"]:
        existing_round, existing_details = _finalize_expired_round2_attempt(
            application_id,
            existing_round,
            existing_details,
            application=application,
        )
        is_already_completed = True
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
            "is_expired": bool(timing["is_expired"] or existing_details.get("expired_auto_submitted")),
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

    status = application.get("decision_status")
    if status != "Shortlisted":
        raise HTTPException(
            status_code=400,
            detail=f"This application is currently '{status}'. Round 2 is only open to Shortlisted candidates.",
        )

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
        _finalize_expired_round2_attempt(
            application_id,
            existing_round,
            pkg_details,
            application=application,
        )
        raise HTTPException(
            status_code=403,
            detail="The 60-minute assessment window has expired. Your attempt was finalized with score 0.",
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


def _persist_round2_submission(
    supabase,
    application_id: str,
    candidate_id: str | None,
    *,
    round2_payload: dict,
    application_patch: dict | None = None,
    round3_payload: dict | None = None,
    events: list[dict] | None = None,
) -> None:
    """Persists a Round 2 submission atomically via one transactional RPC.

    Falls back to the legacy multi-call write only when the Supabase client has
    no rpc helper (older deployments / minimal test fakes). Any RPC error is
    surfaced as 503 without partial writes so the candidate can retry safely.
    """
    prepared_events = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        item = dict(event)
        if not item.get("actor_id") and candidate_id:
            item["actor_id"] = candidate_id
        prepared_events.append(item)

    rpc = getattr(supabase, "rpc", None)
    if callable(rpc):
        try:
            rpc(
                "round2_submit_atomic",
                {
                    "p_application_id": application_id,
                    "p_round2": round2_payload,
                    "p_application_patch": application_patch or {},
                    "p_round3": round3_payload,
                    "p_events": prepared_events,
                },
            ).execute()
            return
        except HTTPException:
            raise
        except Exception as exc:
            logger.warning(
                "Atomic Round 2 submission failed for %s: %s",
                application_id,
                exc,
            )
            raise HTTPException(
                status_code=503,
                detail="Could not save the assessment submission. Please retry.",
            ) from exc

    # Legacy fallback for clients without transactional RPC support.
    supabase.table("application_rounds").upsert(
        {
            "application_id": application_id,
            "round_number": 2,
            **round2_payload,
        },
        on_conflict="application_id,round_number",
    ).execute()
    if application_patch:
        supabase.table("applications").update(application_patch).eq(
            "id", application_id
        ).execute()
    if round3_payload:
        supabase.table("application_rounds").upsert(
            {
                "application_id": application_id,
                "round_number": 3,
                **round3_payload,
            },
            on_conflict="application_id,round_number",
        ).execute()
    for event in prepared_events:
        supabase.table("application_events").insert(
            {"application_id": application_id, **event}
        ).execute()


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
        return _round2_idempotent_response(application_id, existing_round)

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
        _finalize_expired_round2_attempt(
            application_id,
            existing_round,
            pkg_details,
            application=application,
        )
        raise HTTPException(
            status_code=403,
            detail="The 60-minute assessment window has expired. Your attempt was finalized with score 0.",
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
                try:
                    exec_result = execute_code_submission(
                        submitted_lang,
                        submitted_code,
                        all_cases,
                        signature=coding_signature,
                    )
                except CodeExecutionDisabled as exc:
                    raise HTTPException(status_code=503, detail=str(exc)) from exc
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
    stored_integrity = _stored_round2_integrity(
        application_id,
        started_at=pkg_details.get("assessment_started_at"),
    )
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

    auto_submitted_reason = proc.get("auto_submitted_reason")
    if auto_submitted_reason == "candidate_left_round":
        criteria_tags.append("Exited Round Early (Unanswered Scored 0)")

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
        "auto_submitted_reason": auto_submitted_reason,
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

    round2_payload = {
        "round_type": "Technical Quiz",
        "round_status": db_round_status,
        "score": final_score,
        "pass_mark": PASS_THRESHOLD_SCORE,
        "completed_at": now_str,
        "details": audit_details,
    }
    application_patch: dict = {}
    round3_payload: dict | None = None
    events: list[dict] = []
    email_kind: str | None = None

    if passed:
        application_patch = {
            "current_stage": "Interview",
            "current_round_number": 3,
            "updated_at": now_str,
        }
        round3_payload = {
            "round_type": "HR Interview",
            "round_status": "Pending",
            "pass_mark": ROUND3_PASS_MARK,
            "details": {
                "note": f"Auto-qualified for Round 3 AI HR Interview with assessment score {final_score:g}%.",
            },
        }
        email_kind = "passed"

    elif final_score < REVIEW_THRESHOLD_SCORE and not all_coding_passed:
        # Automatic Disqualification for scores below 50%
        application_patch = {
            "decision_status": "Rejected",
            "current_stage": "Closed",
            "updated_at": now_str,
        }
        events.append(
            {
                "action": "auto_disqualified",
                "from_status": "Shortlisted",
                "to_status": "Rejected",
                "metadata": {
                    "score": final_score,
                    "threshold": REVIEW_THRESHOLD_SCORE,
                    "reason": f"Candidate scored {final_score:g}%, below 50% minimum passing mark. Automatically disqualified without recruiter intervention.",
                },
            }
        )
        email_kind = "auto_disqualified"

    events.append(
        {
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
    )

    with _package_lock_for(application_id):
        latest_res = (
            get_supabase()
            .table("application_rounds")
            .select("round_status,score,details,completed_at,started_at")
            .eq("application_id", application_id)
            .eq("round_number", 2)
            .execute()
        )
        latest_round = latest_res.data[0] if latest_res.data else None
        if latest_round and (
            latest_round.get("completed_at")
            or latest_round.get("score") is not None
            or latest_round.get("round_status") in ("Passed", "Failed", "Under Review")
        ):
            return _round2_idempotent_response(application_id, latest_round)

        if latest_round:
            latest_details = latest_round.get("details") or {}
            latest_timing = _assessment_timing(latest_details, latest_round)
            latest_pkg_id = str(latest_details.get("package_id") or "")
            expected_pkg_id = str(
                audit_details.get("scored_package_id") or package_id or ""
            )
            if not latest_timing["is_started"] or (
                latest_pkg_id and expected_pkg_id and latest_pkg_id != expected_pkg_id
            ):
                raise HTTPException(
                    status_code=409,
                    detail="This assessment attempt was reset before submission completed. Reload and start the new attempt.",
                )

        try:
            _persist_round2_submission(
                get_supabase(),
                application_id,
                str(candidate_user.get("user_id") or ""),
                round2_payload=round2_payload,
                application_patch=application_patch,
                round3_payload=round3_payload,
                events=events,
            )
        except HTTPException as exc:
            # Handle multi-worker race if another worker committed or reconducted
            # right between the pre-check above and round2_submit_atomic.
            if exc.status_code == 503:
                recheck_res = (
                    get_supabase()
                    .table("application_rounds")
                    .select("round_status,score,details,completed_at,started_at")
                    .eq("application_id", application_id)
                    .eq("round_number", 2)
                    .execute()
                )
                recheck_round = recheck_res.data[0] if recheck_res.data else None
                if recheck_round and (
                    recheck_round.get("completed_at")
                    or recheck_round.get("score") is not None
                    or recheck_round.get("round_status") in ("Passed", "Failed", "Under Review")
                ):
                    return _round2_idempotent_response(application_id, recheck_round)
                if recheck_round:
                    recheck_details = recheck_round.get("details") or {}
                    recheck_timing = _assessment_timing(recheck_details, recheck_round)
                    recheck_pkg_id = str(recheck_details.get("package_id") or "")
                    expected_pkg_id = str(
                        audit_details.get("scored_package_id") or package_id or ""
                    )
                    if not recheck_timing["is_started"] or (
                        recheck_pkg_id and expected_pkg_id and recheck_pkg_id != expected_pkg_id
                    ):
                        raise HTTPException(
                            status_code=409,
                            detail="This assessment attempt was reset before submission completed. Reload and start the new attempt.",
                        ) from exc
            raise

    if email_kind == "passed":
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

    elif email_kind == "auto_disqualified":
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

    invalidate_application_list_cache()

    try:
        from backend.services.email_service import send_recruiter_progress_email
        from backend.services.applications import _fetch_profile
        cand_prof = _fetch_profile(application.get("candidate_id")) or {}
        r2_status = "Passed" if passed else ("Needs Review" if review_needed else "Failed")
        r2_note = ""
        if review_needed:
            r2_note = "Flagged for recruiter review before advancing."
        send_recruiter_progress_email(
            round_number=2,
            application_id=application_id,
            candidate_name=cand_prof.get("full_name") or "Candidate",
            role_title=(role or {}).get("title") or "Technical Role",
            candidate_email=cand_prof.get("email") or "",
            score=float(final_score) if final_score is not None else None,
            status_label=r2_status,
            summary_items=[("Pass threshold", f"{PASS_THRESHOLD_SCORE:g}%")],
            note=r2_note,
        )
    except Exception as notify_err:
        logger.warning("Could not send Round 2 recruiter notification for %s: %s", application_id, notify_err)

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

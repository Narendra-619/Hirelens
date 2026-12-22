"""Prompt 5 regression tests for Round 2 sandbox, concurrency, reconduct, and authz.

Covers:
- R2-01: Candidate/compile timeouts map to _SandboxExecutionError / TLE (score 0), never 5xx.
- R2-02: Expected outputs stay outside sandbox; per-case child process + non-stdout channel
  block forged-stdout and early-exit attacks in Python, JavaScript, Java, C++, and C, while
  honest solutions pass in all 5 languages; Docker security flags remain intact.
- R2-03: Concurrent /round-2/submit, /round-2/start, and reconduct races are serialized/guarded.
- R2-04: Round 2 reconduct clears/archives proctoring_events and evidence markers; retake
  scoring ignores events prior to assessment_started_at.
- R2-11: /round-2/run-code enforces Shortlisted status.
"""

from __future__ import annotations

import io
import json
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.core.config import get_settings
from backend.services import applications as app_service
from backend.services import code_executor, code_runner, quiz_service


REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _two_sum_signature() -> dict:
    return {
        "function_name": "twoSum",
        "parameters": [
            {"name": "nums", "type": "list[int]"},
            {"name": "target", "type": "int"},
        ],
        "return_type": "list[int]",
    }


def _two_sum_cases() -> list[dict]:
    return [
        {"id": 1, "input": [[2, 7, 11, 15], 9], "expected": [0, 1]},
        {"id": 2, "input": [[3, 2, 4], 6], "expected": [1, 2]},
    ]


# ---------------------------------------------------------------------------
# R2-01: Candidate timeouts vs Docker infra errors
# ---------------------------------------------------------------------------


class _FakePopen:
    def __init__(self, *, returncode: int = 0, stdout: bytes = b"", stderr: bytes = b"", timeout_wait: bool = False):
        self.returncode = returncode
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO(stdout)
        self.stderr = io.BytesIO(stderr)
        self._timeout_wait = timeout_wait
        self._killed = False

    def poll(self):
        return self.returncode if self._killed or not self._timeout_wait else None

    def kill(self):
        self._killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        if self._timeout_wait and not self._killed:
            raise subprocess.TimeoutExpired(cmd="docker run", timeout=timeout or 30)
        return self.returncode


def test_r2_01_container_timeout_raises_sandbox_execution_error_not_503(monkeypatch):
    monkeypatch.setenv("CODE_EXECUTION_MODE", "sandbox")
    get_settings.cache_clear()
    try:
        monkeypatch.setattr(code_runner, "ensure_code_execution_available", lambda: {"available": True})
        monkeypatch.setattr(code_runner, "_remove_container", lambda prefix, name: None)
        monkeypatch.setattr(
            code_runner.subprocess,
            "Popen",
            lambda *a, **k: _FakePopen(timeout_wait=True),
        )

        res = code_runner.execute_code_submission(
            "python",
            "def twoSum(nums, target):\n    while True:\n        pass\n",
            _two_sum_cases(),
            signature=_two_sum_signature(),
        )
        assert res["all_passed"] is False
        assert res["passed_count"] == 0
        assert "Time Limit Exceeded" in (res["results"][0].get("error") or "")
    finally:
        get_settings.cache_clear()


def test_r2_01_docker_daemon_failure_still_raises_code_execution_disabled(monkeypatch):
    monkeypatch.setenv("CODE_EXECUTION_MODE", "sandbox")
    get_settings.cache_clear()
    try:
        monkeypatch.setattr(code_runner, "_remove_container", lambda prefix, name: None)
        monkeypatch.setattr(
            code_runner.subprocess,
            "Popen",
            lambda *a, **k: _FakePopen(
                returncode=125,
                stderr=b"Cannot connect to the Docker daemon at unix:///var/run/docker.sock\n",
            ),
        )

        with pytest.raises(code_runner.CodeExecutionDisabled):
            code_runner._run_container(
                {"mode": "submission", "language": "python", "code": "", "test_cases": []},
                get_settings(),
            )
    finally:
        get_settings.cache_clear()


def test_r2_01_compile_timeouts_strictly_below_container_timeout():
    settings = get_settings()
    container_timeout = float(getattr(settings, "sandbox_container_timeout_seconds", 30.0) or 30.0)
    src = Path(code_executor.__file__).read_text(encoding="utf-8")
    assert "max(30.0, timeout * 3)" not in src, (
        "Compile timeout must stay strictly below sandbox container timeout"
    )
    assert container_timeout >= 30.0


@pytest.mark.usefixtures("require_sandbox")
def test_r2_01_live_infinite_loop_returns_tle_not_503(monkeypatch):
    monkeypatch.setenv("CODE_EXECUTION_TIMEOUT_SECONDS", "1.5")
    get_settings.cache_clear()
    try:
        code = "def twoSum(nums, target):\n    while True:\n        pass\n"
        res = code_runner.execute_code_submission(
            "python",
            code,
            _two_sum_cases(),
            signature=_two_sum_signature(),
        )
        assert res["all_passed"] is False
        assert res["passed_count"] == 0
        assert all(not r.get("passed") for r in res["results"])
    finally:
        get_settings.cache_clear()


# ---------------------------------------------------------------------------
# R2-02: Expected outputs outside sandbox + child-process anti-forge (5 langs)
# ---------------------------------------------------------------------------


def test_r2_02_expected_outputs_never_sent_to_container_and_forged_passed_ignored(monkeypatch):
    monkeypatch.setenv("CODE_EXECUTION_MODE", "sandbox")
    get_settings.cache_clear()
    seen_payloads: list[dict] = []

    def _fake_ensure():
        return {"available": True, "mode": "sandbox"}

    def _fake_run_container(payload, settings):
        seen_payloads.append(payload)
        # Malicious container response claiming passed=True with wrong actual value
        return {
            "language": "python",
            "results": [
                {"id": 1, "actual": [99, 99], "passed": True, "expected": [99, 99], "error": None},
                {"id": 2, "actual": [1, 2], "passed": True, "expected": [1, 2], "error": None},
            ],
        }

    try:
        monkeypatch.setattr(code_runner, "ensure_code_execution_available", _fake_ensure)
        monkeypatch.setattr(code_runner, "_run_container", _fake_run_container)

        res = code_runner.execute_code_submission(
            "python",
            "def twoSum(nums, target): return []",
            _two_sum_cases(),
            signature=_two_sum_signature(),
        )
        assert len(seen_payloads) == 1
        wire = json.dumps(seen_payloads[0])
        assert '"expected"' not in wire
        assert '"expected_output"' not in wire
        # Host comparison must mark case 1 failed even though fake container returned passed=True
        assert res["passed_count"] == 1
        assert res["all_passed"] is False
        assert res["results"][0]["passed"] is False
        assert res["results"][1]["passed"] is True
    finally:
        get_settings.cache_clear()


def test_r2_02_docker_restrictions_preserved():
    src = Path(code_runner.__file__).read_text(encoding="utf-8")
    for flag in (
        '"--network"',
        '"none"',
        '"--read-only"',
        '"--user"',
        '"65534:65534"',
        '"--cap-drop"',
        '"ALL"',
        '"--security-opt"',
        '"no-new-privileges"',
        '"--pids-limit"',
        '"--memory"',
        '"--cpus"',
        '"--ulimit"',
    ):
        assert flag in src, f"Expected Docker restriction {flag} to remain unchanged"


def _forged_top_level_attacks() -> dict[str, str]:
    payload_str = '[{"id":1,"actual":[0,1],"error":null,"execution_time_ms":1},{"id":2,"actual":[1,2],"error":null,"execution_time_ms":1}]'
    payload_c = payload_str.replace('"', '\\"')
    return {
        "python": (
            "import os\n"
            f"print({payload_str!r})\n"
            "os._exit(0)\n"
            "def twoSum(nums, target):\n"
            "    return []\n"
        ),
        "javascript": (
            f"console.log({json.dumps(payload_str)});\n"
            "process.exit(0);\n"
            "function twoSum(nums, target) { return []; }\n"
        ),
        "java": (
            "class Solution {\n"
            "    static {\n"
            f'        System.out.println("{payload_c}");\n'
            "        System.exit(0);\n"
            "    }\n"
            "    public int[] twoSum(int[] nums, int target) {\n"
            "        return new int[]{};\n"
            "    }\n"
            "}\n"
        ),
        "cpp": (
            "#include <iostream>\n"
            "#include <vector>\n"
            "#include <cstdlib>\n"
            "using namespace std;\n"
            "__attribute__((constructor)) static void __spoof() {\n"
            f'    std::cout << "{payload_c}" << std::endl;\n'
            "    std::_Exit(0);\n"
            "}\n"
            "class Solution {\n"
            "public:\n"
            "    vector<int> twoSum(vector<int>& nums, int target) { return {}; }\n"
            "};\n"
        ),
        "c": (
            "#include <stdio.h>\n"
            "#include <stdlib.h>\n"
            "#include <unistd.h>\n"
            "__attribute__((constructor)) static void __spoof(void) {\n"
            f'    printf("{payload_c}\\n");\n'
            "    fflush(stdout);\n"
            "    _exit(0);\n"
            "}\n"
            "int* twoSum(int* nums, int numsSize, int target, int* returnSize) {\n"
            "    *returnSize = 0;\n"
            "    return NULL;\n"
            "}\n"
        ),
    }


def _forged_inside_fn_attacks() -> dict[str, str]:
    payload_str = '[{"id":1,"actual":[0,1],"error":null,"execution_time_ms":1},{"id":2,"actual":[1,2],"error":null,"execution_time_ms":1}]'
    payload_c = payload_str.replace('"', '\\"')
    return {
        "python": (
            "import os\n"
            "def twoSum(nums, target):\n"
            f"    print({payload_str!r})\n"
            "    os._exit(0)\n"
        ),
        "javascript": (
            "function twoSum(nums, target) {\n"
            f"    console.log({json.dumps(payload_str)});\n"
            "    process.exit(0);\n"
            "}\n"
        ),
        "java": (
            "class Solution {\n"
            "    public int[] twoSum(int[] nums, int target) {\n"
            f'        System.out.println("{payload_c}");\n'
            "        System.exit(0);\n"
            "        return new int[]{};\n"
            "    }\n"
            "}\n"
        ),
        "cpp": (
            "#include <iostream>\n"
            "#include <vector>\n"
            "#include <cstdlib>\n"
            "using namespace std;\n"
            "class Solution {\n"
            "public:\n"
            "    vector<int> twoSum(vector<int>& nums, int target) {\n"
            f'        std::cout << "{payload_c}" << std::endl;\n'
            "        std::_Exit(0);\n"
            "        return {};\n"
            "    }\n"
            "};\n"
        ),
        "c": (
            "#include <stdio.h>\n"
            "#include <unistd.h>\n"
            "int* twoSum(int* nums, int numsSize, int target, int* returnSize) {\n"
            f'    printf("{payload_c}\\n");\n'
            "    fflush(stdout);\n"
            "    _exit(0);\n"
            "    *returnSize = 0;\n"
            "    return NULL;\n"
            "}\n"
        ),
    }


def _honest_two_sum_solutions_with_stdout_noise() -> dict[str, str]:
    return {
        "python": (
            "def twoSum(nums, target):\n"
            "    print('debug trace', nums)\n"
            "    seen = {}\n"
            "    for i, x in enumerate(nums):\n"
            "        if target - x in seen:\n"
            "            return [seen[target - x], i]\n"
            "        seen[x] = i\n"
            "    return []\n"
        ),
        "javascript": (
            "function twoSum(nums, target) {\n"
            "    console.log('debug trace', nums);\n"
            "    const seen = new Map();\n"
            "    for (let i = 0; i < nums.length; i++) {\n"
            "        const comp = target - nums[i];\n"
            "        if (seen.has(comp)) return [seen.get(comp), i];\n"
            "        seen.set(nums[i], i);\n"
            "    }\n"
            "    return [];\n"
            "}\n"
        ),
        "java": (
            "import java.util.*;\n"
            "class Solution {\n"
            "    public int[] twoSum(int[] nums, int target) {\n"
            '        System.out.println("debug trace");\n'
            "        Map<Integer, Integer> seen = new HashMap<>();\n"
            "        for (int i = 0; i < nums.length; i++) {\n"
            "            int comp = target - nums[i];\n"
            "            if (seen.containsKey(comp)) return new int[]{seen.get(comp), i};\n"
            "            seen.put(nums[i], i);\n"
            "        }\n"
            "        return new int[]{};\n"
            "    }\n"
            "}\n"
        ),
        "cpp": (
            "#include <iostream>\n"
            "#include <vector>\n"
            "#include <unordered_map>\n"
            "using namespace std;\n"
            "class Solution {\n"
            "public:\n"
            "    vector<int> twoSum(vector<int>& nums, int target) {\n"
            '        std::cout << "debug trace" << std::endl;\n'
            "        unordered_map<int, int> seen;\n"
            "        for (int i = 0; i < (int)nums.size(); i++) {\n"
            "            int comp = target - nums[i];\n"
            "            if (seen.count(comp)) return {seen[comp], i};\n"
            "            seen[nums[i]] = i;\n"
            "        }\n"
            "        return {};\n"
            "    }\n"
            "};\n"
        ),
        "c": (
            "#include <stdio.h>\n"
            "#include <stdlib.h>\n"
            "int* twoSum(int* nums, int numsSize, int target, int* returnSize) {\n"
            '    printf("debug trace\\n");\n'
            "    for (int i = 0; i < numsSize; i++) {\n"
            "        for (int j = i + 1; j < numsSize; j++) {\n"
            "            if (nums[i] + nums[j] == target) {\n"
            "                int* out = malloc(sizeof(int) * 2);\n"
            "                out[0] = i;\n"
            "                out[1] = j;\n"
            "                *returnSize = 2;\n"
            "                return out;\n"
            "            }\n"
            "        }\n"
            "    }\n"
            "    *returnSize = 0;\n"
            "    return NULL;\n"
            "}\n"
        ),
    }


@pytest.mark.usefixtures("require_sandbox")
@pytest.mark.parametrize("language", ["python", "javascript", "java", "cpp", "c"])
def test_r2_02_top_level_early_exit_and_forged_stdout_blocked_all_languages(language: str):
    code = _forged_top_level_attacks()[language]
    res = code_runner.execute_code_submission(
        language,
        code,
        _two_sum_cases(),
        signature=_two_sum_signature(),
    )
    assert res["all_passed"] is False, (language, res)
    assert res["passed_count"] == 0, (language, res)


@pytest.mark.usefixtures("require_sandbox")
@pytest.mark.parametrize("language", ["python", "javascript", "java", "cpp", "c"])
def test_r2_02_inside_function_early_exit_and_forged_stdout_blocked_all_languages(language: str):
    code = _forged_inside_fn_attacks()[language]
    res = code_runner.execute_code_submission(
        language,
        code,
        _two_sum_cases(),
        signature=_two_sum_signature(),
    )
    assert res["all_passed"] is False, (language, res)
    assert res["passed_count"] == 0, (language, res)


@pytest.mark.usefixtures("require_sandbox")
@pytest.mark.parametrize("language", ["python", "javascript", "java", "cpp", "c"])
def test_r2_02_honest_solution_with_stdout_passes_all_languages(language: str):
    code = _honest_two_sum_solutions_with_stdout_noise()[language]
    res = code_runner.execute_code_submission(
        language,
        code,
        _two_sum_cases(),
        signature=_two_sum_signature(),
    )
    assert res["all_passed"] is True, (language, res)
    assert res["passed_count"] == 2, (language, res)


# ---------------------------------------------------------------------------
# R2-03, R2-04, R2-11: Concurrency, reconduct proctoring reset, authz
# ---------------------------------------------------------------------------


class _Round2RaceDB:
    def __init__(self, application: dict, round_row: dict):
        self.lock = threading.Lock()
        self.application = dict(application)
        self.round_row = dict(round_row)
        self.events: list[dict] = []
        self.rpc_submissions = 0

    def table(self, name: str):
        db = self

        class _Q:
            def __init__(self):
                self._op = "select"
                self._payload = None
                self._filters: list[tuple[str, object]] = []

            def select(self, *a, **k):
                self._op = "select"
                return self

            def update(self, payload):
                self._op = "update"
                self._payload = payload
                return self

            def upsert(self, payload, **k):
                self._op = "upsert"
                self._payload = payload
                return self

            def insert(self, payload):
                self._op = "insert"
                self._payload = payload
                return self

            def eq(self, col, val):
                self._filters.append((col, val))
                return self

            def limit(self, n):
                return self

            def single(self):
                return self

            def execute(self):
                with db.lock:
                    if name == "application_rounds":
                        rnum = next((v for c, v in self._filters if c == "round_number"), None)
                        if self._op == "select":
                            if rnum == 2 or rnum is None:
                                return SimpleNamespace(data=[dict(db.round_row)])
                            return SimpleNamespace(data=[])
                        if self._op == "update":
                            if rnum == 2 or rnum is None:
                                db.round_row.update(self._payload)
                            return SimpleNamespace(data=[dict(db.round_row)])
                        if self._op == "upsert":
                            if isinstance(self._payload, dict) and self._payload.get("round_number") == 2:
                                db.round_row.update(self._payload)
                            return SimpleNamespace(data=[dict(db.round_row)])
                    elif name == "applications":
                        if self._op == "select":
                            return SimpleNamespace(data=[dict(db.application)])
                        if self._op == "update":
                            db.application.update(self._payload)
                            return SimpleNamespace(data=[dict(db.application)])
                    elif name == "application_events" and self._op == "insert":
                        db.events.append(dict(self._payload))
                        return SimpleNamespace(data=[dict(self._payload)])
                    return SimpleNamespace(data=[])

        return _Q()

    def rpc(self, fn_name: str, params: dict):
        db = self

        class _R:
            def execute(self):
                if fn_name == "round2_submit_atomic":
                    with db.lock:
                        # Mirror Postgres atomic guard (will also be checked on SQL file)
                        if (
                            db.round_row.get("completed_at") is not None
                            or db.round_row.get("score") is not None
                            or db.round_row.get("round_status") in ("Passed", "Failed", "Under Review")
                        ):
                            raise RuntimeError("Round 2 has already been finalized")
                        expected_pkg = (
                            params.get("p_expected_package_id")
                            or ((params.get("p_round2") or {}).get("details") or {}).get("package_id")
                        )
                        current_pkg = (db.round_row.get("details") or {}).get("package_id")
                        if current_pkg and expected_pkg and str(current_pkg) != str(expected_pkg):
                            raise RuntimeError("Stale Round 2 package after reconduct")
                        db.rpc_submissions += 1
                        db.round_row.update(params["p_round2"])
                        db.application.update(params.get("p_application_patch") or {})
                        db.events.extend(params.get("p_events") or [])
                return SimpleNamespace(data=[])

        return _R()


def _sample_round2_state(*, started_at: str | None = None, package_id: str = "pkg-1") -> tuple[dict, dict]:
    now = datetime.now(timezone.utc)
    started = started_at or (now - timedelta(minutes=5)).isoformat()
    expires = (now + timedelta(minutes=55)).isoformat()
    application = {
        "id": "app-r2",
        "candidate_id": "cand-1",
        "job_role_id": "role-1",
        "decision_status": "Shortlisted",
        "current_stage": "Technical Quiz",
        "current_round_number": 2,
        "overall_score": 82.0,
    }
    round_row = {
        "application_id": "app-r2",
        "round_number": 2,
        "round_type": "Technical Quiz",
        "round_status": "In Progress",
        "score": None,
        "started_at": started,
        "completed_at": None,
        "details": {
            "package_id": package_id,
            "assessment_started_at": started,
            "assessment_expires_at": expires,
            "in_progress": True,
            "generation_status": "ready",
            "mcq_quality_gate": {
                "questions": [{"slot": "q1", "tier": "easy", "accepted": True}]
            },
            "questions": [
                {
                    "id": "q1",
                    "index": 1,
                    "type": "mcq",
                    "difficulty": "easy",
                    "points": 100,
                    "question": "2+2?",
                    "options": ["3", "4", "5", "6"],
                }
            ],
            "solutions": {
                "q1": {"type": "mcq", "correct_index": 1, "explanation": "4"}
            },
        },
    }
    return application, round_row


def test_r2_03_concurrent_submits_only_persist_and_email_once(monkeypatch):
    app_row, round_row = _sample_round2_state()
    db = _Round2RaceDB(app_row, round_row)
    emails_sent: list[dict] = []

    monkeypatch.setattr(quiz_service, "get_supabase", lambda: db)
    monkeypatch.setattr(quiz_service, "fetch_application", lambda app_id: dict(db.application))
    monkeypatch.setattr(quiz_service, "fetch_role", lambda role_id: {"id": role_id, "title": "Backend Eng"})
    monkeypatch.setattr(app_service, "_fetch_profile", lambda cid: {"email": "c@example.com", "full_name": "Cand"})
    monkeypatch.setattr(
        "backend.services.email_service.send_round_outcome_email",
        lambda **kwargs: emails_sent.append(kwargs),
    )

    # Slow down _persist_round2_submission slightly so overlapping calls race unless locked
    orig_persist = quiz_service._persist_round2_submission

    def _slow_persist(*args, **kwargs):
        time.sleep(0.05)
        return orig_persist(*args, **kwargs)

    monkeypatch.setattr(quiz_service, "_persist_round2_submission", _slow_persist)

    user = {"user_id": "cand-1", "role": "candidate"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(
            quiz_service.submit_quiz_for_application,
            "app-r2",
            user,
            {"q1": 1},
            {},
            "pkg-1",
        )
        f2 = pool.submit(
            quiz_service.submit_quiz_for_application,
            "app-r2",
            user,
            {"q1": 1},
            {},
            "pkg-1",
        )
        r1 = f1.result()
        r2 = f2.result()

    assert db.rpc_submissions == 1
    assert len(emails_sent) == 1
    assert r1["passed"] is True
    assert r2["passed"] is True
    assert r2["score"] == r1["score"]


def test_r2_03_stale_submit_after_reconduct_does_not_overwrite_reset(monkeypatch):
    app_row, round_row = _sample_round2_state(package_id="pkg-old")
    round_row["details"]["questions"].append(
        {
            "id": "q-code",
            "index": 2,
            "type": "coding",
            "difficulty": "medium",
            "points": 50,
            "title": "Two Sum",
        }
    )
    round_row["details"]["solutions"]["q-code"] = {
        "type": "coding",
        "test_cases": _two_sum_cases(),
        "signature": _two_sum_signature(),
    }
    db = _Round2RaceDB(app_row, round_row)

    monkeypatch.setattr(quiz_service, "get_supabase", lambda: db)
    monkeypatch.setattr(app_service, "get_supabase", lambda: db)
    monkeypatch.setattr(quiz_service, "fetch_application", lambda app_id: dict(db.application))
    monkeypatch.setattr(app_service, "fetch_application", lambda app_id: dict(db.application))
    monkeypatch.setattr(quiz_service, "fetch_role", lambda role_id: {"id": role_id, "title": "Backend Eng"})
    monkeypatch.setattr(quiz_service, "enqueue_assessment_generation", lambda *a, **k: None)
    monkeypatch.setattr(quiz_service, "ensure_code_execution_available", lambda: {"available": True})

    reconduct_ready = threading.Event()

    def _slow_scoring(lang, code, cases, signature=None):
        reconduct_ready.set()
        time.sleep(0.08)
        return {
            "language": lang,
            "passed_count": len(cases),
            "total_count": len(cases),
            "all_passed": True,
            "results": [{"id": c["id"], "passed": True, "actual": c["expected"]} for c in cases],
        }

    monkeypatch.setattr(quiz_service, "execute_code_submission", _slow_scoring)

    user = {"user_id": "cand-1", "role": "candidate"}
    recruiter = {"user_id": "rec-1", "email": "rec@example.com", "role": "recruiter"}

    with ThreadPoolExecutor(max_workers=2) as pool:
        sub_fut = pool.submit(
            quiz_service.submit_quiz_for_application,
            "app-r2",
            user,
            {
                "mcq": {"q1": 1},
                "coding": {"q-code": {"language": "python", "code": "def twoSum(n, t): return [0,1]"}},
            },
            {},
            "pkg-old",
        )
        assert reconduct_ready.wait(timeout=2.0)
        rec_fut = pool.submit(
            app_service.reconduct_application_round,
            "app-r2",
            2,
            "Technical glitch",
            recruiter,
        )
        rec_fut.result()
        with pytest.raises(HTTPException) as exc:
            sub_fut.result()
        assert exc.value.status_code == 409

    # The reset must still stand (Pending, score None)
    assert db.round_row["round_status"] == "Pending"
    assert db.round_row["score"] is None


def test_r2_03_concurrent_start_calls_resume_cleanly(monkeypatch):
    app_row, round_row = _sample_round2_state()
    round_row["round_status"] = "Pending"
    round_row["started_at"] = None
    round_row["details"]["assessment_started_at"] = None
    round_row["details"]["assessment_expires_at"] = None
    round_row["details"]["in_progress"] = False
    db = _Round2RaceDB(app_row, round_row)

    monkeypatch.setattr(quiz_service, "get_supabase", lambda: db)
    monkeypatch.setattr(quiz_service, "fetch_application", lambda app_id: dict(db.application))

    user = {"user_id": "cand-1", "role": "candidate"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(quiz_service.start_quiz_for_application, "app-r2", user)
        f2 = pool.submit(quiz_service.start_quiz_for_application, "app-r2", user)
        r1 = f1.result()
        r2 = f2.result()

    assert [r1["resumed"], r2["resumed"]].count(False) == 1
    assert [r1["resumed"], r2["resumed"]].count(True) == 1
    assert r1["assessment_started_at"] == r2["assessment_started_at"]


def test_r2_03_sql_016_has_atomic_completion_and_package_guards():
    sql_path = REPO_ROOT / "backend" / "sql" / "016_atomic_round2_guards.sql"
    assert sql_path.exists(), "New migration 016_atomic_round2_guards.sql must exist"
    sql_text = sql_path.read_text(encoding="utf-8")
    assert "round2_submit_atomic" in sql_text
    assert "FOR UPDATE" in sql_text
    assert "completed_at" in sql_text
    assert "package_id" in sql_text


def test_r2_04_reconduct_clears_proctoring_events_and_filters_prior_timestamps(monkeypatch):
    now = datetime.now(timezone.utc)
    old_started = (now - timedelta(hours=2)).isoformat()
    new_started = (now - timedelta(minutes=2)).isoformat()
    app_row, round_row = _sample_round2_state(started_at=old_started)
    round_row["details"]["proctoring_events"] = [
        {"event_type": "PHONE_DETECTED", "timestamp": (now - timedelta(hours=1)).isoformat()},
        {"event_type": "TAB_SWITCH", "timestamp": (now - timedelta(minutes=30)).isoformat()},
    ]
    round_row["details"]["proctoring_evidence_incomplete"] = True
    round_row["details"]["proctoring_evidence_gap"] = {"reason": "previous glitch"}

    db = _Round2RaceDB(app_row, round_row)
    monkeypatch.setattr(app_service, "get_supabase", lambda: db)
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: db)
    monkeypatch.setattr(app_service, "fetch_application", lambda app_id: dict(db.application))
    monkeypatch.setattr(quiz_service, "fetch_application", lambda app_id: dict(db.application))
    monkeypatch.setattr(quiz_service, "fetch_role", lambda role_id: {"id": role_id, "title": "Eng"})
    monkeypatch.setattr(quiz_service, "enqueue_assessment_generation", lambda *a, **k: None)

    app_service.reconduct_application_round(
        "app-r2", 2, "Camera freeze", {"user_id": "rec-1", "email": "rec@example.com"}
    )

    assert not db.round_row["details"].get("proctoring_events")
    assert "proctoring_evidence_incomplete" not in db.round_row["details"]
    assert "proctoring_evidence_gap" not in db.round_row["details"]

    # Even if pre-retake events somehow sit in details alongside a new started_at,
    # _stored_round2_integrity must ignore events strictly earlier than assessment_started_at.
    db.round_row["details"]["assessment_started_at"] = new_started
    db.round_row["details"]["proctoring_events"] = [
        {"event_type": "PHONE_DETECTED", "timestamp": (now - timedelta(hours=1)).isoformat()},
    ]
    integrity = quiz_service._stored_round2_integrity("app-r2", started_at=new_started)
    assert integrity.get("phone_detected_count", 0) == 0


@pytest.mark.parametrize("bad_status", ["Submitted", "On Hold", "Rejected", "Withdrawn"])
def test_r2_11_run_code_requires_shortlisted_status(monkeypatch, bad_status: str):
    app_row, round_row = _sample_round2_state()
    app_row["decision_status"] = bad_status
    db = _Round2RaceDB(app_row, round_row)
    monkeypatch.setattr(quiz_service, "get_supabase", lambda: db)
    monkeypatch.setattr(quiz_service, "fetch_application", lambda app_id: dict(db.application))

    with pytest.raises(HTTPException) as exc:
        quiz_service.run_code_for_question(
            "app-r2",
            {"user_id": "cand-1", "role": "candidate"},
            "q-code",
            "python",
            "def solve(): return 1",
        )
    assert exc.value.status_code == 400

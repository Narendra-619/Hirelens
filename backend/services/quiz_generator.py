"""Dynamic assessment generation, verification, and hardening utilities for Round 2.

Handles:
1. Split parallel generation: Call 1 (18 MCQs), Call 2 (2 Coding problems)
2. Placeholder prompts without trivial identity examples or anchored correct_index
3. Programmatic starter code and test harness generation across 5 languages (JS, Python, Java, C++, C)
4. Programmatic boundary and large test input generation
5. Validation of reference solution via code_runner before serving
6. Second LLM validation pass for MCQs without seeing answer keys
7. Pure-Python structure validator (slot counts, points, options, no all/none of above, back-to-back categories)
8. Post-validation MCQ option shuffling preserving correct answer
9. Deterministic slot sub-topic assignment and fallback rate audit tracking
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import ast
import copy
import hashlib
import json
import logging
import random
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple


def _normalize_question_stem(stem: str | None) -> str:
    """Strips optional `[type/topic] ` labels before deduplicating bank stems (R2-06)."""
    text = str(stem or "").strip()
    if text.startswith("["):
        text = re.sub(r"^\[[^\]]+\]\s*", "", text)
    return text.strip().lower()

from pydantic import ValidationError

from backend.core.config import get_settings
from backend.prompts import (
    ROUND2_PROMPT_VERSION,
    CodingBatchGenerationOutput,
    CodingProblemSpec,
    FunctionSignatureSpec,
    McqBatchGenerationOutput,
    McqQuestionItem,
    McqReviewOutput,
    McqValidationOutput,
    ParameterSpec,
)
from backend.services.code_runner import (
    CodeExecutionDisabled,
    execute_code_submission,
    run_reference_solution,
)
from backend.utils.llm_client import LLMExecutionError, _is_transient_error, call_llm

logger = logging.getLogger(__name__)


class AssessmentGenerationError(RuntimeError):
    """Raised when no fully approved Round 2 assessment package can be built.

    Callers must surface this as a retryable generation failure. Falling back
    to an unapproved bank package is deliberately not an option.
    """

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = True,
        partial_state: Optional[Dict[str, Any]] = None,
    ):
        super().__init__(message)
        self.retryable = bool(retryable)
        self.partial_state = partial_state


# In-memory fallback tracking for audit and measuring fallback rates
_FALLBACK_RECORDS: List[Dict[str, Any]] = []

# Thread-safe process-wide Round 2 Gemini outage circuit breaker.
# Opens after consecutive transport/503/429/timeout failures so subsequent
# candidates fail fast to the pre-audited randomized static bank instead of
# waiting multiple minutes per attempt.
_ROUND2_BREAKER_LOCK = threading.Lock()
_ROUND2_BREAKER_STATE: Dict[str, Any] = {
    "consecutive_failures": 0,
    "opened_until": 0.0,
    "last_reason": "",
}
_ROUND2_THREAD_CTX = threading.local()


def _is_round2_outage_error(exc: Exception) -> bool:
    return isinstance(exc, LLMExecutionError) or _is_transient_error(exc)


def reset_round2_llm_breaker() -> None:
    """Resets the Round 2 LLM circuit breaker (primarily for tests)."""
    with _ROUND2_BREAKER_LOCK:
        _ROUND2_BREAKER_STATE["consecutive_failures"] = 0
        _ROUND2_BREAKER_STATE["opened_until"] = 0.0
        _ROUND2_BREAKER_STATE["last_reason"] = ""


def is_round2_llm_breaker_open() -> bool:
    """True when the Round 2 Gemini breaker is open inside its cooldown window."""
    now = time.monotonic()
    with _ROUND2_BREAKER_LOCK:
        opened_until = float(_ROUND2_BREAKER_STATE.get("opened_until") or 0.0)
        if opened_until <= 0.0:
            return False
        if now < opened_until:
            return True
        # Cooldown elapsed cleanly: transition back to closed/half-open probe.
        _ROUND2_BREAKER_STATE["opened_until"] = 0.0
        _ROUND2_BREAKER_STATE["consecutive_failures"] = 0
        return False


def get_round2_llm_breaker_status() -> Dict[str, Any]:
    now = time.monotonic()
    with _ROUND2_BREAKER_LOCK:
        opened_until = float(_ROUND2_BREAKER_STATE.get("opened_until") or 0.0)
        is_open = opened_until > now
        return {
            "open": is_open,
            "consecutive_failures": int(_ROUND2_BREAKER_STATE.get("consecutive_failures") or 0),
            "remaining_seconds": round(max(0.0, opened_until - now), 1) if is_open else 0.0,
            "last_reason": str(_ROUND2_BREAKER_STATE.get("last_reason") or ""),
        }


def record_round2_llm_success() -> None:
    with _ROUND2_BREAKER_LOCK:
        _ROUND2_BREAKER_STATE["consecutive_failures"] = 0
        _ROUND2_BREAKER_STATE["opened_until"] = 0.0
        _ROUND2_BREAKER_STATE["last_reason"] = ""


def record_round2_llm_failure(reason: str = "") -> bool:
    """Records a Round 2 Gemini outage failure and opens the breaker past threshold."""
    settings = get_settings()
    threshold = max(1, int(getattr(settings, "round2_breaker_failures", 3) or 3))
    cooldown = max(5.0, float(getattr(settings, "round2_breaker_cooldown_seconds", 300.0) or 300.0))
    now = time.monotonic()
    with _ROUND2_BREAKER_LOCK:
        failures = int(_ROUND2_BREAKER_STATE.get("consecutive_failures") or 0) + 1
        _ROUND2_BREAKER_STATE["consecutive_failures"] = failures
        _ROUND2_BREAKER_STATE["last_reason"] = str(reason or "")[:300]
        if failures >= threshold:
            _ROUND2_BREAKER_STATE["opened_until"] = now + cooldown
            logger.warning(
                "[ROUND2-BREAKER] Opening Round 2 Gemini circuit breaker for %.0fs after %d consecutive outage failures (%s)",
                cooldown,
                failures,
                _ROUND2_BREAKER_STATE["last_reason"],
            )
            return True
        return False


def _set_round2_deadline(deadline: Optional[float]) -> Optional[float]:
    prev = getattr(_ROUND2_THREAD_CTX, "deadline", None)
    _ROUND2_THREAD_CTX.deadline = deadline
    return prev


def _get_round2_deadline() -> Optional[float]:
    return getattr(_ROUND2_THREAD_CTX, "deadline", None)


def _round2_call_budget(
    default_timeout: float = 90.0,
    timeout_setting: str = "round2_llm_timeout_seconds",
) -> Tuple[float, int]:
    """Returns (per_call_timeout_seconds, max_retry_passes) bounded by active budget."""
    settings = get_settings()
    configured = float(getattr(settings, timeout_setting, default_timeout) or default_timeout)
    retry_passes = max(1, int(getattr(settings, "round2_max_retry_passes", 3) or 3))
    deadline = _get_round2_deadline()
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 2.0:
            raise LLMExecutionError("Round 2 generation time budget exhausted")
        configured = max(5.0, min(configured, remaining))
    return configured, retry_passes


def _submit_with_deadline(executor: ThreadPoolExecutor, fn: Any, *args: Any, **kwargs: Any):
    deadline = _get_round2_deadline()

    def _runner():
        prev = _set_round2_deadline(deadline)
        try:
            return fn(*args, **kwargs)
        finally:
            _set_round2_deadline(prev)

    return executor.submit(_runner)


# --------------------------------------------------------------------------
# 1. Fallback Tracking
# --------------------------------------------------------------------------

def record_fallback(
    application_id: str,
    role_title: str,
    component: str,  # "mcq", "coding", "structure", "full"
    slot_id: str,
    reason: str,
) -> None:
    """Records every fallback event with its reason so fallback rates can be audited."""
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "application_id": application_id,
        "role_title": role_title,
        "component": component,
        "slot_id": slot_id,
        "reason": reason,
    }
    _FALLBACK_RECORDS.append(entry)
    logger.warning(
        "[ROUND2-FALLBACK] App '%s' [%s/%s]: %s",
        application_id, component, slot_id, reason
    )


def get_fallback_records(application_id: Optional[str] = None) -> List[Dict[str, Any]]:
    """Returns recorded fallback events, optionally filtered by application_id."""
    if application_id:
        return [r for r in _FALLBACK_RECORDS if r.get("application_id") == application_id]
    return list(_FALLBACK_RECORDS)


def clear_fallback_records() -> None:
    _FALLBACK_RECORDS.clear()


def _normalize_difficulty_label(value: Any) -> str:
    """Normalizes LLM-produced difficulty labels to the lowercase contract.

    Models frequently return "Easy" / "MEDIUM" even when the schema documents
    lowercase values.  Tier selection is case-sensitive, so without this a
    successful LLM response is silently replaced by the static bank.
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


def _normalize_mcq_difficulties(mcqs: Optional[List[Dict[str, Any]]]) -> Optional[List[Dict[str, Any]]]:
    """Normalizes difficulty labels in-place and returns the same list."""
    if not isinstance(mcqs, list):
        return mcqs
    for q in mcqs:
        if isinstance(q, dict):
            q["difficulty"] = _normalize_difficulty_label(q.get("difficulty"))
    return mcqs


def _resolve_generation_source(
    llm_mcq_count: int,
    bank_mcq_count: int,
    llm_coding_count: int,
    bank_coding_count: int,
) -> str:
    """Returns a truthful provenance label for the generated package."""
    llm_total = llm_mcq_count + llm_coding_count
    bank_total = bank_mcq_count + bank_coding_count
    if llm_total <= 0:
        return "fallback_pool"
    if bank_total <= 0:
        return "gemini_dynamic"
    return "mixed"


# --------------------------------------------------------------------------
# 2. Programmatic Starter Code Generator for all 5 Languages
# --------------------------------------------------------------------------

def _map_c_type(name: str, type_str: str) -> Tuple[str, Optional[str]]:
    """Returns (param_c_declaration, optional_size_param_declaration)."""
    t = (type_str or "int").lower()
    if "list[int]" in t or "int[]" in t or "array[int]" in t:
        return f"int* {name}", f"int {name}Size"
    if "list[str]" in t or "string[]" in t or "array[str]" in t:
        return f"char** {name}", f"int {name}Size"
    if "str" in t or "string" in t:
        return f"const char* {name}", None
    if "bool" in t:
        return f"bool {name}", None
    if "float" in t or "double" in t:
        return f"double {name}", None
    return f"int {name}", None


def _map_c_return(ret_type_str: str) -> Tuple[str, str]:
    """Returns (c_return_type, c_default_return_statement)."""
    r = (ret_type_str or "int").lower()
    if "list[int]" in r or "int[]" in r or "array[int]" in r:
        return "int*", "*returnSize = 0;\n    return NULL;"
    if "list[str]" in r or "string[]" in r or "array[str]" in r:
        return "char**", "*returnSize = 0;\n    return NULL;"
    if "str" in r or "string" in r:
        return "char*", 'return "";'
    if "bool" in r:
        return "bool", "return false;"
    if "float" in r or "double" in r:
        return "double", "return 0.0;"
    return "int", "return 0;"


def _map_cpp_type(type_str: str) -> str:
    t = (type_str or "int").lower()
    if "list[int]" in t or "int[]" in t:
        return "vector<int>&"
    if "list[str]" in t or "string[]" in t:
        return "vector<string>&"
    if "str" in t or "string" in t:
        return "string"
    if "bool" in t:
        return "bool"
    if "float" in t or "double" in t:
        return "double"
    return "int"


def _map_cpp_ret(ret_type_str: str) -> Tuple[str, str]:
    r = (ret_type_str or "int").lower()
    if "list[int]" in r or "int[]" in r:
        return "vector<int>", "{}"
    if "list[str]" in r or "string[]" in r:
        return "vector<string>", "{}"
    if "str" in r or "string" in r:
        return "string", '""'
    if "bool" in r:
        return "bool", "false"
    if "float" in r or "double" in r:
        return "double", "0.0"
    return "int", "0"


def _map_java_type(type_str: str) -> str:
    t = (type_str or "int").lower()
    if "list[int]" in t or "int[]" in t:
        return "int[]"
    if "list[str]" in t or "string[]" in t:
        return "String[]"
    if "str" in t or "string" in t:
        return "String"
    if "bool" in t:
        return "boolean"
    if "float" in t or "double" in t:
        return "double"
    return "int"


def _map_java_ret(ret_type_str: str) -> Tuple[str, str]:
    r = (ret_type_str or "int").lower()
    if "list[int]" in r or "int[]" in r:
        return "int[]", "new int[0]"
    if "list[str]" in r or "string[]" in r:
        return "String[]", "new String[0]"
    if "str" in r or "string" in r:
        return "String", '""'
    if "bool" in r:
        return "boolean", "false"
    if "float" in r or "double" in r:
        return "double", "0.0"
    return "int", "0"


def _map_js_type(type_str: str) -> str:
    t = (type_str or "int").lower()
    if "list[int]" in t or "int[]" in t:
        return "number[]"
    if "list[str]" in t or "string[]" in t:
        return "string[]"
    if "str" in t or "string" in t:
        return "string"
    if "bool" in t:
        return "boolean"
    return "number"


def _map_js_default(ret_type_str: str) -> str:
    r = (ret_type_str or "int").lower()
    if "list" in r or "[]" in r:
        return "[]"
    if "str" in r or "string" in r:
        return '""'
    if "bool" in r:
        return "false"
    return "0"


def generate_starter_code(
    fn_name: str,
    params: List[Dict[str, str]],
    return_type: str,
) -> Dict[str, str]:
    """Generates consistent starter code across all 5 supported languages programmatically.

    Ensures the C starter is never empty and contains complete type declarations
    including size pointers and returnSize.
    """
    clean_fn = fn_name.strip() if fn_name and fn_name.strip() else "solution"

    # Starters intentionally do not return a default value. A default would be
    # a valid (if incomplete) answer for every empty-result case, which let a
    # candidate submit the starter unchanged and collect partial credit. The
    # validator also executes these starters and rejects any problem they can
    # pass, but a throwing placeholder is the first line of defence.
    #
    # 1. Python Starter
    py_params = [f"{p.get('name', 'arg')}: {p.get('type', 'Any')}" for p in params]
    doc_params = [f"    :type {p.get('name', 'arg')}: {p.get('type', 'Any')}" for p in params]
    py_docs = "\n".join(doc_params)
    py_code = (
        f"def {clean_fn}({', '.join(py_params)}) -> {return_type}:\n"
        f'    """\n'
        f'{py_docs}\n'
        f'    :rtype: {return_type}\n'
        f'    """\n'
        f"    # Write your solution here\n"
        f'    raise NotImplementedError("Not implemented")'
    )

    # 2. JavaScript Starter
    js_params = [p.get("name", "arg") for p in params]
    js_docs = [f" * @param {{{_map_js_type(p.get('type', ''))}}} {p.get('name', 'arg')}" for p in params]
    js_docs_str = "\n".join(js_docs)
    js_code = (
        f"/**\n"
        f"{js_docs_str}\n"
        f" * @return {{{_map_js_type(return_type)}}}\n"
        f" */\n"
        f"function {clean_fn}({', '.join(js_params)}) {{\n"
        f"    // Write your solution here\n"
        f'    throw new Error("Not implemented");\n'
        f"}}"
    )

    # 3. Java Starter
    java_params = [f"{_map_java_type(p.get('type', ''))} {p.get('name', 'arg')}" for p in params]
    java_ret, _java_default = _map_java_ret(return_type)
    java_code = (
        f"import java.util.*;\n\n"
        f"class Solution {{\n"
        f"    public {java_ret} {clean_fn}({', '.join(java_params)}) {{\n"
        f"        // Write your solution here\n"
        f'        throw new UnsupportedOperationException("Not implemented");\n'
        f"    }}\n"
        f"}}"
    )

    # 4. C++ Starter
    cpp_params = [f"{_map_cpp_type(p.get('type', ''))} {p.get('name', 'arg')}" for p in params]
    cpp_ret, _cpp_default = _map_cpp_ret(return_type)
    cpp_code = (
        f"#include <iostream>\n"
        f"#include <vector>\n"
        f"#include <string>\n"
        f"#include <unordered_map>\n"
        f"#include <algorithm>\n"
        f"#include <stdexcept>\n"
        f"using namespace std;\n\n"
        f"class Solution {{\n"
        f"public:\n"
        f"    {cpp_ret} {clean_fn}({', '.join(cpp_params)}) {{\n"
        f"        // Write your solution here\n"
        f'        throw std::logic_error("Not implemented");\n'
        f"    }}\n"
        f"}};"
    )

    # 5. C Starter (programmatically generated, guaranteed non-empty)
    c_params = []
    for p in params:
        c_t, extra = _map_c_type(p.get("name", "arg"), p.get("type", ""))
        c_params.append(c_t)
        if extra:
            c_params.append(extra)

    c_ret, _c_ret_stmt = _map_c_return(return_type)
    is_list_return = "list" in return_type.lower() or "[]" in return_type.lower()
    if is_list_return:
        c_params.append("int* returnSize")

    c_code = (
        f"#include <stdio.h>\n"
        f"#include <stdlib.h>\n"
        f"#include <string.h>\n"
        f"#include <stdbool.h>\n\n"
        f"{c_ret} {clean_fn}({', '.join(c_params)}) {{\n"
        f"    // Write your solution here\n"
        + ("    *returnSize = 0;\n" if is_list_return else "")
        + f"    abort();\n"
        f"}}"
    )

    return {
        "python": py_code,
        "javascript": js_code,
        "java": java_code,
        "cpp": cpp_code,
        "c": c_code,
    }


# --------------------------------------------------------------------------
# 3. Boundary and Large Scale Test Input Generation
# --------------------------------------------------------------------------

def _is_int_value(value: Any) -> bool:
    """True for real integers, excluding bool (which subclasses int)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _python_shape(value: Any) -> str:
    """Returns a readable Python shape such as ``list[list[int]]``."""
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, dict):
        return "dict"
    if isinstance(value, (list, tuple)):
        if not value:
            return "list"
        shapes = {_python_shape(item) for item in value}
        if len(shapes) == 1:
            return f"list[{next(iter(shapes))}]"
        return "list[mixed]"
    return type(value).__name__


def _normalize_declared_type(declared: str) -> str:
    return (declared or "").strip().lower().replace(" ", "")


_SUPPORTED_DECLARED_TYPES = {
    "int", "integer", "long",
    "str", "string",
    "bool", "boolean",
    "list[int]", "int[]", "array[int]",
    "list[str]", "string[]", "array[str]",
}

_FUNCTION_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_RESERVED_FUNCTION_NAMES = {
    "main", "class", "def", "function", "int", "str", "bool", "list",
    "return", "if", "else", "for", "while", "new", "public", "static",
    "void", "const", "struct", "vector", "string",
}


def _is_valid_function_name(name: str) -> bool:
    return bool(name) and bool(_FUNCTION_NAME_RE.match(name)) and name not in _RESERVED_FUNCTION_NAMES


def _declared_type_from_value(value: Any) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, str):
        return "str"
    if isinstance(value, (list, tuple)):
        if not value:
            return ""
        if all(_is_int_value(item) for item in value):
            return "list[int]"
        if all(isinstance(item, str) for item in value):
            return "list[str]"
    return ""


_PY_DEF_RE = re.compile(
    r"def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\((.*?)\)\s*(?:->\s*([^:\n]+))?:",
    re.DOTALL,
)


def _parse_python_starter(starter: str) -> Tuple[str, List[Dict[str, str]], str]:
    """Extracts the declared function, parameter types and return type.

    Bank problems predate signatures. Their Python starter already contains the
    full contract, so it is the most reliable source for a legacy package.
    """
    match = _PY_DEF_RE.search(starter or "")
    if not match:
        return "", [], ""
    fn_name = match.group(1)
    raw_params = (match.group(2) or "").strip()
    raw_return = (match.group(3) or "").strip()
    params: List[Dict[str, str]] = []
    if raw_params:
        for chunk in raw_params.split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            if ":" in chunk:
                name, declared = chunk.split(":", 1)
            else:
                name, declared = chunk, ""
            declared = declared.split("=", 1)[0].strip()
            name = name.split("=", 1)[0].strip()
            if not name:
                continue
            normalized = _normalize_declared_type(declared)
            params.append(
                {
                    "name": name,
                    "type": normalized if normalized in _SUPPORTED_DECLARED_TYPES else "int",
                }
            )
    return fn_name, params, _normalize_declared_type(raw_return)


def infer_coding_signature(problem: Dict[str, Any]) -> Dict[str, Any]:
    """Returns a complete signature for a problem, including legacy bank items.

    Generated problems already carry a signature. Bank problems do not, and a
    missing signature used to mean "fall back to any callable named solution"
    in Python/JS and "compile C as C++" in the runner. Inferring the contract
    from the starter code keeps strict dispatch and the real C harness usable
    for every package.
    """
    signature = problem.get("signature")
    if isinstance(signature, dict):
        fn_name = str(signature.get("function_name") or "").strip()
        params = [
            p for p in (signature.get("parameters") or []) if isinstance(p, dict)
        ]
        ret_type = str(signature.get("return_type") or "").strip()
        if fn_name and params and ret_type:
            return {
                "function_name": fn_name,
                "parameters": params,
                "return_type": ret_type,
                "order_matters": bool(signature.get("order_matters", True)),
            }

    starters = problem.get("starter_code") or {}
    fn_name, params, ret_type = _parse_python_starter(str(starters.get("python") or ""))

    cases = list(problem.get("test_cases") or []) + list(
        problem.get("hidden_test_cases") or []
    )
    if not params:
        for case in cases:
            raw_input = case.get("input") if isinstance(case, dict) else None
            if isinstance(raw_input, (list, tuple)):
                args = list(raw_input)
            elif raw_input is None:
                continue
            else:
                args = [raw_input]
            inferred = [_declared_type_from_value(value) for value in args]
            if all(inferred):
                params = [
                    {"name": f"arg{index + 1}", "type": kind}
                    for index, kind in enumerate(inferred)
                ]
                break
    if not ret_type:
        for case in cases:
            expected = case.get("expected") if isinstance(case, dict) else None
            inferred = _declared_type_from_value(expected)
            if inferred:
                ret_type = inferred
                break

    return {
        "function_name": fn_name if _is_valid_function_name(fn_name) else "solution",
        "parameters": params,
        "return_type": ret_type or "int",
        "order_matters": True,
    }


def _is_supported_declared_type(declared: str) -> bool:
    """True when a declared type fits the starter-code generators.

    Nested list types are deliberately excluded: the five-language starters
    cannot express them, so accepting one would ship broken starter code.
    """
    return _normalize_declared_type(declared) in _SUPPORTED_DECLARED_TYPES


def _value_matches_declared_type(declared: str, value: Any) -> bool:
    """Checks one value against the restricted Round 2 type contract.

    Unknown declared types are treated as compatible so an unforeseen type is
    never rejected by this pre-flight check alone.
    """
    declared = _normalize_declared_type(declared)
    if not declared:
        return True
    if declared in {"int", "integer", "long"}:
        return _is_int_value(value)
    if declared in {"float", "double", "number"}:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if declared in {"str", "string"}:
        return isinstance(value, str)
    if declared in {"bool", "boolean"}:
        return isinstance(value, bool)
    if declared in {"dict", "object", "map"}:
        return isinstance(value, dict)
    if declared.startswith("list[") and declared.endswith("]"):
        if not isinstance(value, (list, tuple)):
            return False
        inner = declared[5:-1]
        return all(_value_matches_declared_type(inner, item) for item in value)
    if declared.endswith("[]"):
        if not isinstance(value, (list, tuple)):
            return False
        inner = declared[:-2]
        return all(_value_matches_declared_type(inner, item) for item in value)
    return True


def _split_base_input_args(inp: Any, param_count: int) -> Optional[List[Any]]:
    """Maps one ``base_test_cases`` input onto the declared parameters.

    Inputs are stored as a list of arguments. For a single-parameter function,
    a bare list is the argument itself, not a list of arguments.
    """
    if param_count <= 0:
        return None
    if isinstance(inp, (list, tuple)):
        if len(inp) == param_count:
            return list(inp)
        if param_count == 1:
            return [list(inp) if isinstance(inp, tuple) else inp]
        return None
    return [inp] if param_count == 1 else None


def _signature_type_error(params: List[Dict[str, Any]]) -> Optional[str]:
    """Rejects any parameter outside the five-type Round 2 contract."""
    for index, param in enumerate(params):
        declared = str(param.get("type") or "int")
        if not _is_supported_declared_type(declared):
            name = param.get("name") or f"arg{index}"
            return (
                f"Unsupported signature type: parameter '{name}' declared {declared}; "
                "supported types are int, str, bool, list[int], list[str]"
            )
    return None


def _signature_shape_error(
    params: List[Dict[str, Any]],
    fn_param_count: int,
    base_inputs: List[Any],
) -> Optional[str]:
    """Rejects a signature whose declared types contradict the base inputs.

    Runs before boundary generation so a contract mismatch is reported clearly
    instead of surfacing as an opaque exception from a synthetic input.
    """
    declared_count = len(params)
    if declared_count == 0:
        return None

    type_error = _signature_type_error(params)
    if type_error:
        return type_error

    if fn_param_count and declared_count != fn_param_count:
        return (
            f"Signature mismatch: {declared_count} parameter(s) declared but the "
            f"reference solution accepts {fn_param_count}"
        )

    for case_index, inp in enumerate(base_inputs, start=1):
        args = _split_base_input_args(inp, declared_count)
        if args is None:
            return (
                f"Signature mismatch: base test case #{case_index} does not provide "
                f"{declared_count} argument(s)"
            )
        for index, (param, value) in enumerate(zip(params, args)):
            declared = str(param.get("type") or "int")
            if not _value_matches_declared_type(declared, value):
                name = param.get("name") or f"arg{index}"
                return (
                    f"Signature mismatch: parameter '{name}' declared {declared}, "
                    f"but base test case #{case_index} has {_python_shape(value)}"
                )
    return None


def _sample_for_param(
    params: List[Dict[str, Any]],
    base_inputs: List[Any],
    index: int,
) -> Any:
    """Returns the first observed value for a parameter, or None."""
    for inp in base_inputs:
        args = _split_base_input_args(inp, len(params))
        if args is not None and index < len(args):
            return args[index]
    return None


def _declared_element_type(declared: str) -> str:
    """Returns the element type of a declared list type."""
    declared = (declared or "").strip().lower().replace(" ", "")
    if declared.startswith("list[") and declared.endswith("]"):
        return declared[5:-1]
    if declared.endswith("[]"):
        return declared[:-2]
    return "int"


def _boundary_kind(sample: Any, declared: str) -> str:
    """Classifies a parameter from its observed sample, then its declared type."""
    if isinstance(sample, list):
        if sample and isinstance(sample[0], list):
            row = sample[0]
            if row and all(isinstance(item, str) for item in row):
                return "list_list_str"
            return "list_list_int"
        if sample and isinstance(sample[0], str):
            return "list_str"
        if sample and isinstance(sample[0], bool):
            return "list_bool"
        if sample and isinstance(sample[0], float):
            return "list_float"
        if sample and _is_int_value(sample[0]):
            return "list_int"
        inner = _declared_element_type(declared)
        if "list[" in inner:
            return "list_list_str" if "str" in inner else "list_list_int"
        if "str" in inner:
            return "list_str"
        if "bool" in inner:
            return "list_bool"
        if "float" in inner:
            return "list_float"
        return "list_int"
    if isinstance(sample, str):
        return "str"
    if isinstance(sample, bool):
        return "bool"
    if isinstance(sample, float):
        return "float"
    if _is_int_value(sample):
        return "int"

    declared = (declared or "").strip().lower().replace(" ", "")
    if declared.startswith("list[") or declared.endswith("[]"):
        inner = _declared_element_type(declared)
        if "list[" in inner:
            return "list_list_str" if "str" in inner else "list_list_int"
        if "str" in inner:
            return "list_str"
        if "bool" in inner:
            return "list_bool"
        if "float" in inner:
            return "list_float"
        return "list_int"
    if "str" in declared:
        return "str"
    if "bool" in declared:
        return "bool"
    if "float" in declared:
        return "float"
    return "int"


def _empty_value(value: Any) -> Any:
    """Smallest possible value: an empty collection or string."""
    if isinstance(value, list):
        return []
    if isinstance(value, str):
        return ""
    return value


def _first_element(value: Any) -> Any:
    """Single-record variant instead of the synthetic ``[1]``/``["a"]`` table entry."""
    if isinstance(value, list) and value:
        return [copy.deepcopy(value[0])]
    if isinstance(value, str) and value:
        return value[:1]
    return value


def _duplicate_first_element(value: Any) -> Any:
    if isinstance(value, list) and value:
        repeats = max(2, min(3, len(value)))
        return [copy.deepcopy(value[0]) for _ in range(repeats)]
    return value


def _append_first_element(value: Any) -> Any:
    if isinstance(value, list) and value:
        return [copy.deepcopy(item) for item in value] + [copy.deepcopy(value[0])]
    return value


def _append_last_element(value: Any) -> Any:
    """Appends the last element so a sorted input stays non-decreasing."""
    if isinstance(value, list) and value:
        return [copy.deepcopy(item) for item in value] + [copy.deepcopy(value[-1])]
    return value


_MAX_SCALE_LENGTH = 250


def _scale_target_length(maximum: Optional[int]) -> int:
    """Largest scale case the problem's own constraints allow.

    A fixed 250-element scale case violated the declared maximum ("between 1
    and 100 strings") on the served package.  The scale case is now capped at
    the declared maximum when there is one.
    """
    if maximum is None:
        return _MAX_SCALE_LENGTH
    return max(0, min(_MAX_SCALE_LENGTH, maximum))


def _scale_to_large(value: Any, maximum: Optional[int] = None) -> Any:
    if isinstance(value, list) and value:
        target = _scale_target_length(maximum)
        if target <= 0:
            return []
        return [copy.deepcopy(value[i % len(value)]) for i in range(target)]
    if isinstance(value, str) and value:
        target = _MAX_SCALE_LENGTH if maximum is None else max(
            0, min(_MAX_SCALE_LENGTH, maximum)
        )
        if target <= 0:
            return ""
        return (value * ((target // len(value)) + 1))[:target]
    return value


def _scale_ordered_to_large(value: Any, maximum: Optional[int] = None) -> Any:
    """Scales a sorted list without breaking its order.

    Cycling the original values (``[1,3,5] -> [1,3,5,1,3,5]``) produced a
    250-element hidden case that was not sorted even though the problem
    declared it sorted.  Repeating the last value preserves the contract.
    """
    if isinstance(value, list) and value:
        target = _scale_target_length(maximum)
        if target <= 0:
            return []
        return [copy.deepcopy(value[-1]) for _ in range(target)]
    return _scale_to_large(value, maximum)


def _reverse_sequence(value: Any) -> Any:
    if isinstance(value, list):
        return [copy.deepcopy(item) for item in reversed(value)]
    return value


def _constraint_text(constraints: Any) -> str:
    if isinstance(constraints, (list, tuple)):
        return " ".join(str(item) for item in constraints)
    return str(constraints or "")


_COUNT_NOUNS = (
    r"(?:strings?|integers?|ints?|numbers?|elements?|items?|entries|records?|"
    r"values?|lines?|logs?|tokens?|words?|characters?|chars?)"
)


def _declared_length_ranges(
    constraints: Any,
) -> Dict[str, Tuple[Optional[int], Optional[int]]]:
    """Extracts declared (minimum, maximum) collection lengths from prose.

    Keyed by parameter name; the empty string holds a limit the prose states
    without naming a parameter (``between 1 and 100 strings``), which applies
    to every collection argument.  Recognising the count phrasing matters: an
    unrecognised minimum let a hidden ``[]`` reach a problem that requires at
    least one element, and an unrecognised maximum let a 250-element scale
    case exceed a declared maximum of 100.
    """
    entries: Dict[str, List[Tuple[Optional[int], Optional[int]]]] = {}

    def record(
        name: str,
        minimum: Optional[int] = None,
        maximum: Optional[int] = None,
    ) -> None:
        entries.setdefault(name, []).append((minimum, maximum))

    text = _constraint_text(constraints)

    # Named forms: `1 <= len(x)`, `len(x) >= 1`, `1 <= x.length`, `x.size >= 1`.
    for match in re.finditer(
        r"(\d+)\s*<=\s*(?:len\(\s*([A-Za-z_]\w*)\s*\)|([A-Za-z_]\w*)\s*\.\s*(?:length|size))",
        text,
    ):
        record(match.group(2) or match.group(3) or "", minimum=int(match.group(1)))
    for match in re.finditer(
        r"(?:len\(\s*([A-Za-z_]\w*)\s*\)|([A-Za-z_]\w*)\s*\.\s*(?:length|size))\s*>=\s*(\d+)",
        text,
    ):
        record(match.group(1) or match.group(2) or "", minimum=int(match.group(3)))

    # Named maxima: `len(x) <= 100`, `x.length <= 100`, `len(x) < 101`.
    for match in re.finditer(
        r"(?:len\(\s*([A-Za-z_]\w*)\s*\)|([A-Za-z_]\w*)\s*\.\s*(?:length|size))\s*(<=|<)\s*(\d+)",
        text,
    ):
        bound = int(match.group(4)) - (1 if match.group(3) == "<" else 0)
        record(match.group(1) or match.group(2) or "", maximum=max(0, bound))

    # Unnamed count forms: `between 1 and 100 strings`, `at most 50 entries`.
    for match in re.finditer(
        rf"between\s+(\d+)\s+and\s+(\d+)\s+{_COUNT_NOUNS}\b", text, re.IGNORECASE
    ):
        record("", minimum=int(match.group(1)), maximum=int(match.group(2)))
    for match in re.finditer(
        rf"(?:at\s+least|minimum\s+of)\s+(\d+)\s+{_COUNT_NOUNS}\b", text, re.IGNORECASE
    ):
        record("", minimum=int(match.group(1)))
    for match in re.finditer(
        rf"(?:at\s+most|no\s+more\s+than|maximum\s+of|up\s+to)\s+(\d+)\s+{_COUNT_NOUNS}\b",
        text,
        re.IGNORECASE,
    ):
        record("", maximum=int(match.group(1)))
    for match in re.finditer(
        r"length\s+(?:is\s+)?between\s+(\d+)\s+and\s+(\d+)", text, re.IGNORECASE
    ):
        record("", minimum=int(match.group(1)), maximum=int(match.group(2)))

    limits: Dict[str, Tuple[Optional[int], Optional[int]]] = {}
    for name, bounds in entries.items():
        minima = [minimum for minimum, _ in bounds if minimum is not None]
        maxima = [maximum for _, maximum in bounds if maximum is not None]
        limits[name] = (max(minima) if minima else None, min(maxima) if maxima else None)
    return limits


def _allows_empty_inputs(constraints: Any) -> bool:
    """Whether the problem's own constraints permit an empty input.

    Mirrors the phrasings the generator itself uses (``1 <= len``, "at least
    1", "between 1 and N", "non-empty"), so a hidden ``[]`` is never fed to a
    problem that declares a minimum size.
    """
    text = _constraint_text(constraints).lower()
    if not text:
        return True
    limits = _declared_length_ranges(constraints)
    if any((minimum or 0) >= 1 for minimum, _ in limits.values()):
        return False
    return not re.search(r"at least 1|non-?empty|>=\s*1\b|length\s*(>|\u2265)\s*0", text)


def _constraint_clauses(constraints: Any) -> List[str]:
    if isinstance(constraints, (list, tuple)):
        return [str(item) for item in constraints if str(item).strip()]
    text = str(constraints or "")
    return [part for part in re.split(r"[.;]\s*", text) if part.strip()]


def _declares_ordered_inputs(constraints: Any) -> bool:
    """True only when an *input* list is declared sorted.

    Constraints often contain both ``Both arrays are sorted`` and ``Return the
    result in sorted order``.  Treating the output clause as an input contract
    made the boundary generator avoid reversing inputs it was allowed to
    reverse; treating it as input is harmless, but silently accepting an
    unsorted hidden input is not.  Clauses that talk about the return value
    are ignored here.
    """
    for clause in _constraint_clauses(constraints):
        lowered = clause.lower()
        if "sorted" not in lowered and "non-decreasing" not in lowered:
            continue
        if re.search(r"\b(return|returns|returned|output|result|print)\b", lowered):
            continue
        return True
    return False


def _declared_min_lengths(constraints: Any) -> Dict[str, int]:
    """Extracts per-parameter minimum list lengths from constraint prose."""
    return {
        name: int(minimum)
        for name, (minimum, _) in _declared_length_ranges(constraints).items()
        if minimum is not None
    }


def _declared_minimum_for(constraints: Any, param_name: str) -> int:
    limits = _declared_length_ranges(constraints)
    named = limits.get(param_name)
    if named and named[0] is not None:
        return int(named[0])
    generic = limits.get("")
    if generic and generic[0] is not None:
        return int(generic[0])
    # A generic "at least 1" or a bare `1 <= n` clause applies to every
    # collection parameter when it cannot be tied to one name.
    if not _allows_empty_inputs(constraints):
        return 1
    return 0


def _declared_maximum_for(constraints: Any, param_name: str) -> Optional[int]:
    limits = _declared_length_ranges(constraints)
    candidates = [
        limits.get(param_name, (None, None))[1],
        limits.get("", (None, None))[1],
    ]
    maxima = [value for value in candidates if value is not None]
    return min(maxima) if maxima else None


def _value_matches_declared_input_type(value: Any, declared: Any) -> bool:
    normalized = str(declared or "").strip().lower().replace(" ", "")
    if normalized.startswith("list[") or normalized.endswith("[]"):
        if not isinstance(value, list):
            return False
        inner = _declared_element_type(normalized)
        if "list[" in inner:
            return True
        if "str" in inner:
            return all(isinstance(item, str) for item in value)
        if "bool" in inner:
            return all(isinstance(item, bool) for item in value)
        if "float" in inner:
            return all(isinstance(item, (int, float)) and not isinstance(item, bool) for item in value)
        return all(isinstance(item, int) and not isinstance(item, bool) for item in value)
    if "str" in normalized:
        return isinstance(value, str)
    if "bool" in normalized:
        return isinstance(value, bool)
    if "float" in normalized:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, int) and not isinstance(value, bool)


def coding_expected_is_default(value: Any, return_type: Any) -> bool:
    """True when a value is the placeholder a no-op implementation returns.

    Used by both the generation gate and scoring. A test whose expected value is
    the type's default (0, "", [], False) can be satisfied without implementing
    the task, so passing only those cases must never earn partial credit.
    """
    normalized = _normalize_declared_type(str(return_type or "int"))
    if normalized in {"int", "integer", "long"}:
        return _is_int_value(value) and value == 0
    if normalized in {"str", "string"}:
        return value == ""
    if normalized in {"bool", "boolean"}:
        return value is False
    if normalized in {
        "list[int]", "int[]", "array[int]",
        "list[str]", "string[]", "array[str]",
    }:
        return isinstance(value, (list, tuple)) and len(value) == 0
    return value is None


def validate_case_against_constraints(
    params: List[Dict[str, Any]],
    inputs: List[Any],
    constraints: Any,
) -> List[str]:
    """Checks one generated input against the problem's declared constraints.

    The hidden suite is only valid if its inputs obey the same contract the
    candidate reads.  The concrete bug this prevents: a 250-element hidden
    case that cycles a sorted array and therefore is not sorted, while the
    description says the input is sorted.
    """
    errors: List[str] = []
    if not isinstance(inputs, list) or len(inputs) != len(params):
        return errors

    ordered = _declares_ordered_inputs(constraints)

    for param, value in zip(params, inputs):
        name = str(param.get("name") or "input")
        declared_type = param.get("type")
        if not _value_matches_declared_input_type(value, declared_type):
            errors.append(
                f"input '{name}' does not match its declared type {declared_type}"
            )
            continue
        if not isinstance(value, list):
            continue

        minimum = _declared_minimum_for(constraints, name)
        if minimum and len(value) < minimum:
            errors.append(
                f"input '{name}' has length {len(value)} but the constraints require at least {minimum}"
            )

        maximum = _declared_maximum_for(constraints, name)
        if maximum is not None and len(value) > maximum:
            errors.append(
                f"input '{name}' has length {len(value)} but the constraints allow at most {maximum}"
            )

        if ordered and len(value) > 1:
            try:
                is_ordered = all(left <= right for left, right in zip(value, value[1:]))
            except TypeError:
                is_ordered = True
            if not is_ordered:
                errors.append(
                    f"input '{name}' violates the declared sorted/non-decreasing order"
                )

    return errors


def generate_boundary_and_large_inputs(
    params: List[Dict[str, Any]],
    base_inputs: List[List[Any]],
    constraints: Any = None,
    exclude_inputs: Optional[List[Any]] = None,
) -> List[List[Any]]:
    """Generates boundary, edge and large-scale inputs from the model's own examples.

    A fixed per-type table (``[]``, ``["dup", "dup"]``, ``-1``, ``item_N``)
    used to be injected into every problem regardless of what that problem
    declared.  Those inputs contradicted the stated constraints ("every entry
    is a well-formed log line", "0 <= starts[i] < ends[i]"), so a correct,
    spec-trusting solution failed the hidden suite while a hardcoded return
    value passed it.

    Variants are now mutations of ``base_inputs`` — inputs the model itself
    declared valid — so shape, format and value ranges survive, and no
    synthetic value can contradict a stated constraint.
    """
    allow_empty = _allows_empty_inputs(constraints)
    ordered = _declares_ordered_inputs(constraints)

    max_bounds = [
        _declared_maximum_for(constraints, str(param.get("name") or "input"))
        for param in params
    ]
    min_bounds = [
        _declared_minimum_for(constraints, str(param.get("name") or "input"))
        for param in params
    ]

    def _empty(value: Any, index: int) -> Any:
        return _empty_value(value)

    def _first(value: Any, index: int) -> Any:
        return _first_element(value)

    def _duplicate(value: Any, index: int) -> Any:
        return _duplicate_first_element(value)

    def _scale(value: Any, index: int) -> Any:
        maximum = max_bounds[index] if index < len(max_bounds) else None
        scale_fn = _scale_ordered_to_large if ordered else _scale_to_large
        return scale_fn(value, maximum)

    def _reverse(value: Any, index: int) -> Any:
        return _reverse_sequence(value)

    def _append(value: Any, index: int) -> Any:
        append_fn = _append_last_element if ordered else _append_first_element
        return append_fn(value)

    mutations: List[Any] = [_empty if allow_empty else _first]
    mutations.extend([_first, _duplicate, _scale])
    if not ordered:
        mutations.append(_reverse)
    mutations.append(_append)

    generated: List[List[Any]] = []
    seen: set[str] = set()
    excluded: set[str] = set()
    for entry in exclude_inputs or []:
        try:
            excluded.add(json.dumps(entry, default=str, sort_keys=True))
        except (TypeError, ValueError):
            continue

    def _bounds_error(variant: List[Any]) -> bool:
        for index, value in enumerate(variant):
            if not isinstance(value, list):
                continue
            minimum = min_bounds[index] if index < len(min_bounds) else 0
            maximum = max_bounds[index] if index < len(max_bounds) else None
            if minimum and len(value) < minimum:
                return True
            if maximum is not None and len(value) > maximum:
                return True
        return False

    def _cap_to_declared_maximum(index: int, value: Any) -> Any:
        maximum = max_bounds[index] if index < len(max_bounds) else None
        if isinstance(value, list) and maximum is not None and len(value) > maximum:
            return value[:maximum]
        return value

    def _add(variant: List[Any]) -> None:
        variant = [
            _cap_to_declared_maximum(index, copy.deepcopy(value))
            for index, value in enumerate(variant)
        ]
        # Parallel list parameters describe one record per position (e.g.
        # ``starts``/``ends``).  Different synthetic lengths make otherwise
        # correct reference solutions raise IndexError, which rejected valid
        # second coding problems and forced the fixed bank problem instead.
        list_lengths = [len(value) for value in variant if isinstance(value, list)]
        if len(list_lengths) > 1:
            shared_length = min(list_lengths)
            variant = [
                value[:shared_length] if isinstance(value, list) else value
                for value in variant
            ]
            # Revalidate after truncation: a parallel-list alignment that drops
            # below a declared minimum is not a legal case, so drop it instead
            # of feeding an out-of-contract input to the reference solution.
            if _bounds_error(variant):
                return
        key = json.dumps(variant, default=str, sort_keys=True)
        if key in seen or key in excluded:
            return
        seen.add(key)
        generated.append(variant)

    def _apply(mutation: Any, base: Any) -> None:
        if not isinstance(base, list):
            base = [base]
        _add([mutation(copy.deepcopy(value), index) for index, value in enumerate(base)])

    for index, mutation in enumerate(mutations):
        if len(generated) >= 5:
            break
        if not base_inputs:
            break
        _apply(mutation, base_inputs[index % len(base_inputs)])

    # Top up from the remaining examples and mutations so deduplication or an
    # excluded case cannot shrink a valid hidden suite below requirement.
    for mutation in mutations:
        if len(generated) >= 5:
            break
        for base in base_inputs:
            if len(generated) >= 5:
                break
            _apply(mutation, base)

    return generated[:5]


# --------------------------------------------------------------------------
# 4. Reference Solution Execution & Coding Problem Validation
# --------------------------------------------------------------------------

# Modules a graded algorithm may legitimately import. Everything else
# (os, sys, subprocess, socket, ctypes, ...) is refused before execution.
_ALLOWED_REFERENCE_MODULES = {
    "math",
    "cmath",
    "collections",
    "itertools",
    "functools",
    "heapq",
    "bisect",
    "statistics",
    "string",
    "re",
    "random",
    "decimal",
    "fractions",
    "operator",
    "typing",
    "dataclasses",
    "enum",
    "abc",
    "copy",
    "array",
}

_FORBIDDEN_REFERENCE_NAMES = {
    "__import__",
    "eval",
    "exec",
    "compile",
    "open",
    "input",
    "globals",
    "locals",
    "vars",
    "getattr",
    "setattr",
    "delattr",
    "breakpoint",
    "exit",
    "quit",
    "memoryview",
    "object",
    "type",
}

def _reference_code_violation(code: str) -> str | None:
    """Static gate for LLM-authored reference solutions.

    The reference solution is untrusted model output. It now runs only inside
    the sandboxed subprocess runner, and this gate is the second layer: reject
    imports outside the allowlist, dunder access and known escape helpers
    before the code is ever written to disk.
    """
    try:
        tree = ast.parse(code or "")
    except SyntaxError:
        return None  # Reported later as a syntax error by the caller.

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in _ALLOWED_REFERENCE_MODULES:
                    return f"Import of '{alias.name}' is not permitted in a reference solution"
        elif isinstance(node, ast.ImportFrom):
            root = str(node.module or "").split(".")[0]
            if node.level or root not in _ALLOWED_REFERENCE_MODULES:
                return f"Import from '{node.module}' is not permitted in a reference solution"
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                return f"Access to '{node.attr}' is not permitted in a reference solution"
        elif isinstance(node, ast.Name):
            if node.id.startswith("__"):
                return f"Use of '{node.id}' is not permitted in a reference solution"
            if node.id in _FORBIDDEN_REFERENCE_NAMES:
                return f"Use of '{node.id}' is not permitted in a reference solution"
    return None


_STUB_RETURN_VALUES: Dict[str, str] = {
    "int": "0",
    "float": "0.0",
    "str": "''",
    "bool": "False",
    "list[int]": "[]",
    "list[str]": "[]",
}


def _constant_stub_source(fn_name: str, ret_type: str) -> str:
    """A signature-agnostic solution that returns one constant value.

    Used to prove the hidden suite actually discriminates: if this passes every
    hidden case, the suite measures nothing.
    """
    normalized = (ret_type or "int").replace(" ", "").lower()
    canonical = {
        "integer": "int",
        "long": "int",
        "string": "str",
        "boolean": "bool",
        "int[]": "list[int]",
        "array[int]": "list[int]",
        "string[]": "list[str]",
        "array[str]": "list[str]",
    }.get(normalized, normalized)
    value = _STUB_RETURN_VALUES.get(canonical, "0")
    return f"def {fn_name}(*args, **kwargs):\n    return {value}\n"


_FORMAT_TOKEN_RE = re.compile(r"\[([A-Z][A-Z0-9_]{2,})\]")


def _collect_strings(value: Any) -> List[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        collected: List[str] = []
        for item in value:
            collected.extend(_collect_strings(item))
        return collected
    if isinstance(value, dict):
        collected = []
        for item in value.values():
            collected.extend(_collect_strings(item))
        return collected
    return []


def _format_template_mismatch(problem: Dict[str, Any]) -> Optional[str]:
    """Rejects a description that promises a bracketed format the examples ignore.

    The concrete bug: the description said records are ``[CONTAINER_ID]
    [STATUS]`` while every example and test case was ``pod-1 CRITICAL``.
    Only descriptions containing at least two adjacent upper-case bracket
    placeholders are treated as a format contract, so ordinary prose that
    happens to use square brackets is unaffected.
    """
    description = str(problem.get("description") or "")
    pairs = re.findall(
        r"\[([A-Z][A-Z0-9_]{2,})\][^\n]{0,30}\[([A-Z][A-Z0-9_]{2,})\]",
        description,
    )
    if not pairs:
        return None

    examples = problem.get("examples") or []
    if not isinstance(examples, list) or not examples:
        return None

    sample_strings: List[tuple[str, bool]] = []
    for example in examples:
        raw = ""
        if isinstance(example, dict):
            raw = str(example.get("input") or "")
        elif example is not None:
            raw = str(example)
        if not raw.strip():
            continue
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            parsed = None
        if parsed is not None:
            sample_strings.extend((text, False) for text in _collect_strings(parsed))
        else:
            sample_strings.append((raw, True))

    if not sample_strings:
        return None

    def _has_inner_brackets(text: str, is_raw: bool) -> bool:
        if is_raw:
            return text.count("[") > 1 and text.count("]") > 1
        return "[" in text and "]" in text

    if any(_has_inner_brackets(text, is_raw) for text, is_raw in sample_strings):
        return None

    template = f"[{pairs[0][0]}] [{pairs[0][1]}]"
    return (
        "Description format template "
        f"'{template}' is not followed by any example input; "
        "examples show bare values without the bracketed fields"
    )


_SELECTION_RULE_RE = re.compile(
    r"\breturn\s+the\s+[a-z][a-z _-]*\s+with\s+the\s+"
    r"(?:highest|lowest|largest|smallest|greatest|maximum|minimum|most|fewest)\b"
)
_NO_RESULT_RULE_RE = re.compile(
    r"(?:if\s+(?:no|none|there\s+(?:are|is)\s+no)|when\s+no|otherwise|else\s+return|"
    r"return\s+an?\s+empty|empty\s+(?:string|list|array|container)|"
    r"no\s+[a-z][a-z _-]*\s+(?:has|have|had|contains?|contain|exists?|qualif(?:y|ies))|"
    r"zero\s+(?:failures|errors|matches|results))\b"
)


def _description_example_contract_issue(problem: Dict[str, Any]) -> Optional[str]:
    """Flags a description whose selection rule contradicts an example.

    The concrete bug: the description said "return the container with the
    highest failure count; ties go to the lexicographically first container"
    but every example (and the reference solution) returned ``""`` when no
    container had a failure.  A description that selects a best/worst record
    must also state what is returned when nothing qualifies; otherwise the
    grader's expected value contradicts the text the candidate reads.
    """
    description = str(problem.get("description") or "").lower()
    if not _SELECTION_RULE_RE.search(description):
        return None
    if _NO_RESULT_RULE_RE.search(description):
        return None

    examples = problem.get("examples") or []
    if not isinstance(examples, list):
        return None
    for example in examples:
        if not isinstance(example, dict):
            continue
        raw = example.get("output")
        if raw is None:
            continue
        raw_text = str(raw).strip()
        if raw_text == "":
            parsed: Any = ""
        else:
            try:
                parsed = json.loads(raw_text)
            except (TypeError, ValueError):
                continue
        if isinstance(parsed, (list, str)) and not parsed:
            return (
                "Description returns the record with the highest/lowest value but "
                "never states what is returned when no record qualifies, while an "
                "example returns an empty value; state the no-result return value "
                "explicitly"
            )
    return None


def _selection_rule_empty_case_issue(
    problem: Dict[str, Any],
    cases: List[Dict[str, Any]],
) -> Optional[str]:
    """Catches a selection-rule contract hole visible only after execution.

    ``_description_example_contract_issue`` checks the authored examples, but a
    problem can pass that check and still return an empty sentinel on a base
    test case.  The served code_1 did exactly this: its description promised
    "the container with the highest failure count" and its third public case
    expected ``""`` when every container was healthy, without ever stating that
    sentinel.  A correct, spec-trusting solution could not know what to return.
    """
    description = str(problem.get("description") or "").lower()
    if not _SELECTION_RULE_RE.search(description):
        return None
    if _NO_RESULT_RULE_RE.search(description):
        return None

    for case in cases:
        expected = case.get("expected")
        is_empty = (
            isinstance(expected, str) and expected.strip() == ""
        ) or (isinstance(expected, list) and not expected)
        if is_empty:
            return (
                "Description returns the record with the highest/lowest value but "
                "never states what is returned when no record qualifies, while "
                f"test case #{case.get('id')} expects an empty value; state the "
                "no-result return value explicitly"
            )
    return None


def validate_coding_problem(
    problem: Dict[str, Any],
    timeout: float = 3.0,
) -> Tuple[bool, str, Dict[str, Any]]:
    """Validates a generated coding problem using backend.services.code_runner.

    Executes the reference solution against all visible and hidden test cases.
    If the reference solution fails any case, times out, or errors, the problem
    is discarded. Returns (is_valid, reason, assembled_problem).
    """
    ref_code = str(problem.get("reference_solution") or "").strip()
    if ref_code.startswith("```"):
        lines = ref_code.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        ref_code = "\n".join(lines).strip()
    if not ref_code:
        return False, "Missing reference solution code", {}

    sig = problem.get("signature") or {}
    fn_name = str(sig.get("function_name") or "solution").strip()
    params = sig.get("parameters") or []
    ret_type = str(sig.get("return_type") or "int").strip()

    if not _is_valid_function_name(fn_name):
        return False, (
            f"Invalid function_name '{fn_name}'. Use a plain identifier that is "
            "valid in Python, JavaScript, Java, C++ and C."
        ), {}

    if not _is_supported_declared_type(ret_type):
        return False, (
            f"Unsupported signature type: return_type declared {ret_type}; "
            "supported types are int, str, bool, list[int], list[str]"
        ), {}

    param_type_error = _signature_type_error(params)
    if param_type_error:
        return False, param_type_error, {}

    format_issue = _format_template_mismatch(problem)
    if format_issue:
        return False, format_issue, {}

    contract_issue = _description_example_contract_issue(problem)
    if contract_issue:
        return False, contract_issue, {}

    # The reference solution is untrusted model output. The static gate rejects
    # imports and dunder access, and every callable invocation runs in the
    # sandboxed subprocess runner instead of this process.
    violation = _reference_code_violation(ref_code)
    if violation:
        return False, violation, {}

    # Gather base inputs from LLM
    raw_base_inputs = problem.get("base_test_cases") or []
    base_inputs: List[List[Any]] = []
    for item in raw_base_inputs:
        if isinstance(item, dict) and "input" in item:
            inp = item["input"]
            base_inputs.append(inp if isinstance(inp, list) else [inp])
        elif isinstance(item, list):
            base_inputs.append(item)

    supplied_base_inputs = bool(base_inputs)
    if not base_inputs:
        base_inputs = [[[1, 2, 3]], [[0]], [[-1]]]

    if supplied_base_inputs:
        early_shape_error = _signature_shape_error(params, len(params), base_inputs)
        if early_shape_error:
            return False, early_shape_error, {}

        for index, base_input in enumerate(base_inputs, start=1):
            constraint_errors = validate_case_against_constraints(
                params, base_input, problem.get("constraints")
            )
            if constraint_errors:
                return False, (
                    f"Base test case #{index} violates the declared constraints: "
                    + "; ".join(constraint_errors)
                ), {}

    visible_inputs = base_inputs[:3]

    # Generate boundary and large inputs programmatically, inside the
    # problem's own declared constraints.  Visible cases are excluded so a
    # hidden case never duplicates a public one; if exclusion leaves too few
    # distinct variants, fall back to the unfiltered suite.
    boundary_inputs = generate_boundary_and_large_inputs(
        params,
        base_inputs,
        problem.get("constraints"),
        exclude_inputs=visible_inputs,
    )
    if len(boundary_inputs) < 3:
        boundary_inputs = generate_boundary_and_large_inputs(
            params, base_inputs, problem.get("constraints")
        )

    boundary_errors: List[str] = []
    for index, boundary_input in enumerate(boundary_inputs, start=1):
        for error in validate_case_against_constraints(
            params, boundary_input, problem.get("constraints")
        ):
            boundary_errors.append(f"boundary case #{index}: {error}")
    if boundary_errors:
        return False, (
            "Generated boundary input violates the declared constraints: "
            + "; ".join(boundary_errors)
        ), {}

    sampled_inputs = visible_inputs + boundary_inputs

    # One subprocess computes every expected value. A reference solution that
    # loops forever inside a function is killed at the timeout instead of
    # pinning an API worker, and it never touches this process's memory.
    try:
        reference_run = run_reference_solution(
            ref_code,
            sampled_inputs,
            declared_param_count=len(params) or 1,
            function_name=fn_name,
            timeout=timeout,
        )
    except CodeExecutionDisabled:
        # No runner means we cannot verify the reference solution. Propagate
        # instead of treating it as a bad problem and silently serving the
        # static bank, which would produce an unsubmittable assessment.
        raise
    except Exception as exc:  # noqa: BLE001 - surfaced as a rejection reason
        return False, f"Code runner execution failure: {exc}", {}

    if not reference_run.get("ok"):
        return False, (
            "Reference solution syntax error: "
            f"{reference_run.get('error') or 'could not be executed'}"
        ), {}
    if not reference_run.get("has_callable"):
        return False, f"No callable function matching '{fn_name}' found in reference solution", {}

    num_params = int(reference_run.get("num_params") or (len(params) or 1))
    if supplied_base_inputs:
        shape_error = _signature_shape_error(params, num_params, base_inputs)
        if shape_error:
            return False, shape_error, {}

    produced = reference_run.get("results") or []

    # Build visible test cases (at least 3)
    public_cases = []
    tc_counter = 1
    for offset, inp in enumerate(visible_inputs):
        entry = produced[offset] if offset < len(produced) else {}
        if not entry.get("ok"):
            return False, (
                f"Reference solution threw exception on base input {inp}: "
                f"{entry.get('error') or 'no result returned'}"
            ), {}
        public_cases.append({
            "id": tc_counter,
            "description": f"Public Case #{tc_counter}",
            "input": entry.get("normalized_input"),
            "expected": entry.get("value"),
        })
        tc_counter += 1

    # Top up to three visible cases by reusing the first computed result
    # instead of invoking the solution again in this process.
    while len(public_cases) < 3:
        first_entry = produced[0] if produced else {}
        if first_entry.get("ok"):
            expected = first_entry.get("value")
            norm_inp = first_entry.get("normalized_input")
        else:
            expected = 0
            first_input = base_inputs[0] if base_inputs else []
            norm_inp = first_input if isinstance(first_input, list) else [first_input]
        public_cases.append({
            "id": tc_counter,
            "description": f"Public Case #{tc_counter}",
            "input": norm_inp,
            "expected": expected,
        })
        tc_counter += 1

    # Build hidden test cases (boundary + edge + large scale).  Variants are
    # derived from the problem's own examples, so a reference solution that
    # crashes on one is genuinely fragile and the problem is rejected.
    hidden_cases = []
    h_counter = 101
    boundary_offset = len(visible_inputs)
    for index, inp in enumerate(boundary_inputs):
        entry = produced[boundary_offset + index] if boundary_offset + index < len(produced) else {}
        if not entry.get("ok"):
            return False, (
                f"Reference solution threw exception on boundary input {inp}: "
                f"{entry.get('error') or 'no result returned'}"
            ), {}
        hidden_cases.append({
            "id": h_counter,
            "description": f"Hidden Boundary/Scale Case #{h_counter}",
            "input": entry.get("normalized_input"),
            "expected": entry.get("value"),
        })
        h_counter += 1

    if len(hidden_cases) < 3:
        return False, (
            "Could not derive at least 3 in-contract hidden cases from the "
            "declared constraints and base test cases"
        ), {}

    all_cases = public_cases + hidden_cases

    # A selection rule that can match nothing needs an explicit sentinel.  This
    # check runs after the reference solution because the empty value only
    # appears in a computed public/hidden case, not necessarily in the authored
    # examples.
    empty_case_issue = _selection_rule_empty_case_issue(problem, all_cases)
    if empty_case_issue:
        return False, empty_case_issue, {}

    # The declared return type must match what the reference solution actually returns.
    for case in all_cases:
        expected = case.get("expected")
        if expected is None:
            continue
        if not _value_matches_declared_type(ret_type, expected):
            return False, (
                f"Return type mismatch: declared {ret_type}, but reference solution "
                f"returned {_python_shape(expected)} on test case #{case.get('id')}"
            ), {}

    # Validate against sandboxed code_runner
    runner_signature = {
        "function_name": fn_name,
        "parameters": params,
        "return_type": ret_type,
        "order_matters": bool(sig.get("order_matters", True)),
    }
    try:
        run_res = execute_code_submission(
            "python", ref_code, all_cases, signature=runner_signature
        )
        passed = run_res.get("passed_count", 0)
        total = run_res.get("total_count", len(all_cases))
        if not run_res.get("all_passed") or passed != total:
            first_fail = next((r for r in run_res.get("results", []) if not r.get("passed")), {})
            err = first_fail.get("error") or f"Expected {first_fail.get('expected')} but got {first_fail.get('actual')}"
            return False, f"Reference solution failed test case #{first_fail.get('id')}: {err}", {}
    except Exception as exc:
        return False, f"Code runner execution failure: {exc}", {}

    # Degeneracy gate: a suite whose expected values are all identical, or
    # which a constant stub satisfies completely, cannot tell a real solution
    # apart from `return 0` / `return ""`.  This must cover public and hidden
    # cases: a default answer that passes a public case is still free credit.
    distinct_expected = {
        json.dumps(case.get("expected"), default=str, sort_keys=True)
        for case in all_cases
    }
    if len(distinct_expected) <= 1:
        only_value = next(iter(distinct_expected), "")
        return False, (
            f"Test suite is degenerate: all {len(all_cases)} cases expect "
            f"{only_value[:60]}. Base test cases must vary enough that mutating "
            "them yields different answers."
        ), {}

    positive_cases = [
        case for case in all_cases
        if not coding_expected_is_default(case.get("expected"), ret_type)
    ]
    negative_cases = [
        case for case in all_cases
        if coding_expected_is_default(case.get("expected"), ret_type)
    ]
    if not positive_cases:
        return False, (
            "Test suite has no positive case: every expected value is the "
            f"default for {ret_type} (0, \"\", [] or False), so a no-op would "
            "earn credit. Add a case whose correct result is non-default."
        ), {}
    if not negative_cases:
        return False, (
            "Test suite has no negative case: include at least one case whose "
            f"correct result is the default for {ret_type} (0, \"\", [] or "
            "False) so the no-result/zero path is exercised."
        ), {}

    try:
        stub_result = execute_code_submission(
            "python",
            _constant_stub_source(fn_name, ret_type),
            all_cases,
            signature=runner_signature,
        )
        stub_passed = int(stub_result.get("passed_count") or 0)
    except CodeExecutionDisabled:
        raise
    except Exception:
        stub_passed = 0
    if stub_passed == len(all_cases):
        return False, (
            "Test suite is degenerate: a constant stub passes all "
            f"{len(all_cases)} public and hidden cases."
        ), {}

    # Generate programmatic starter code across all 5 languages and prove that
    # the unmodified starter fails every served case. The starter is what the
    # candidate sees first; if it passes even one test, that test is free
    # credit for doing nothing.
    starters = generate_starter_code(fn_name, params, ret_type)
    for language, starter_code in starters.items():
        try:
            starter_result = execute_code_submission(
                language,
                starter_code,
                all_cases,
                signature=runner_signature,
            )
        except CodeExecutionDisabled:
            raise
        except Exception as exc:
            return False, (
                f"Could not execute the {language} starter code: {exc}"
            ), {}
        starter_passed = int(starter_result.get("passed_count") or 0)
        if starter_passed:
            passed_ids = [
                result.get("id")
                for result in (starter_result.get("results") or [])
                if result.get("passed")
            ]
            return False, (
                f"The {language} starter code passes {starter_passed} of "
                f"{len(all_cases)} test case(s) {passed_ids}; a candidate could "
                "submit the starter unchanged and earn credit."
            ), {}

    assembled = {
        "id": problem.get("id") or "code_1",
        "type": "coding",
        "difficulty": problem.get("difficulty") or "easy",
        "points": problem.get("points") or 12,
        "topic": problem.get("topic") or "Applied Algorithms",
        "title": problem.get("title") or "Coding Challenge",
        "description": problem.get("description") or "",
        "constraints": problem.get("constraints") or [],
        "examples": problem.get("examples") or [],
        "starter_code": starters,
        "signature": {
            "function_name": fn_name,
            "parameters": params,
            "return_type": ret_type,
            "order_matters": bool(sig.get("order_matters", True)),
        },
        "test_cases": public_cases,
        "hidden_test_cases": hidden_cases,
        "reference_solution": ref_code,
    }

    return True, "Validated", assembled


# --------------------------------------------------------------------------
# 4b. Deterministic MCQ Content Checks
# --------------------------------------------------------------------------

# A hard question should ask the candidate to diagnose evidence or weigh a
# trade-off.  A stem that starts with a one-fact lookup and contains no
# evidence (log, command output, metric, manifest, failure state) is a recall
# question wearing a hard tag.
_RECALL_STEM_RE = re.compile(
    r"^\s*(what\s+(is|are|does|do)|which\s+(command|flag|file|port)|"
    r"which\s+of\s+the\s+following\s+(is|does|best\s+describes)|"
    r"what\s+is\s+the\s+purpose)",
    re.IGNORECASE,
)
_EVIDENCE_RE = re.compile(
    r"`|=>?|\bstatus\s*=|exit\s+code|\berror\b|\bfail(s|ed|ure)?\b|\blog(s|ged)?\b|"
    r"traceback|\bmetric\b|\balert\b|\boutput\b|\bmanifest\b|\bscenario\b|"
    r"\bincident\b|\bproduction\b|\bdeploy(ment|ed|ing)?\b|\bafter\b|\bduring\b|"
    r"\bwhile\b|\byou\b|\byour\s+team\b",
    re.IGNORECASE,
)
_METRIC_TOKEN_RE = re.compile(
    r"\b[a-z][a-z0-9_]*(?:_total|_seconds|_bytes|_count|_info|_sum)\b"
)
_RESOURCE_METRIC_HINTS: Dict[str, Tuple[str, ...]] = {
    "cpu": ("cpu",),
    "memory": ("memory", "mem_", "rss", "working_set"),
    "disk": ("disk", "filesystem", "fs_"),
}


def _mcq_slot_tier(slot_index: int) -> str:
    """0-based position to the blueprint tier: 10 easy, 5 medium, 3 hard."""
    if slot_index < 10:
        return "easy"
    if slot_index < 15:
        return "medium"
    return "hard"


def _slot_subtopic(subtopics: Dict[str, Any], slot_index: int) -> str:
    if slot_index < 10:
        pool = subtopics.get("easy_subtopics") or []
        return str(pool[slot_index]) if slot_index < len(pool) else ""
    if slot_index < 15:
        pool = subtopics.get("medium_subtopics") or []
        offset = slot_index - 10
        return str(pool[offset]) if offset < len(pool) else ""
    pool = subtopics.get("hard_subtopics") or []
    offset = slot_index - 15
    return str(pool[offset]) if offset < len(pool) else ""


def _option_texts(mcq: Dict[str, Any]) -> List[str]:
    options = mcq.get("options")
    if not isinstance(options, list):
        return []
    return [str(option) for option in options]


def _metric_resource_issue(mcq: Dict[str, Any]) -> Optional[str]:
    """Flags a stem whose stated resource contradicts its named metric.

    The concrete failure this catches: a stem about "high CPU" whose query is
    ``rate(http_requests_total[5m])``.  Both cannot describe the same signal,
    so at least one of the stem, options or explanation is wrong.
    """
    question = str(mcq.get("question") or "")
    lowered = question.lower()
    if not re.search(r"\b(cpu|memory|disk)\b", lowered):
        return None
    if not re.search(r"alert|high|spike|usage|saturat|exhaust|throttl", lowered):
        return None

    combined = " ".join(
        [question, *_option_texts(mcq), str(mcq.get("explanation") or "")]
    ).lower()
    metrics = set(_METRIC_TOKEN_RE.findall(combined))
    if not metrics:
        return None

    for resource, hints in _RESOURCE_METRIC_HINTS.items():
        if not re.search(rf"\b{resource}\b", lowered):
            continue
        if not any(hint in metric for metric in metrics for hint in hints):
            sample = ", ".join(sorted(metrics)[:3])
            return (
                f"Stem discusses {resource.upper()} but the named metric(s) "
                f"({sample}) measure a different resource"
            )
    return None


def _hard_recall_issue(mcq: Dict[str, Any]) -> Optional[str]:
    question = str(mcq.get("question") or "").strip()
    if not _RECALL_STEM_RE.match(question):
        return None
    if _EVIDENCE_RE.search(question):
        return None
    return (
        "Hard slot reads as single-fact recall: no log, command output, metric, "
        "manifest or failure evidence to diagnose"
    )


def _terraform_module_variable_issue(mcq: Dict[str, Any]) -> Optional[str]:
    """Catches the ``module`` input-variable "meta-argument" false premise.

    Passing values into a module uses arguments named after the module's
    variables; Terraform's meta-arguments are ``count``, ``for_each``,
    ``depends_on``, ``provider`` and ``lifecycle``.  This is a narrow,
    high-precision check for that specific terminology error.
    """
    question = str(mcq.get("question") or "").lower()
    if "meta-argument" not in question and "meta argument" not in question:
        return None
    if "module" not in question:
        return None
    if not re.search(r"input\s+variable|variable\s+name|pass\s+.*variable", question):
        return None
    return (
        "Module input variables are passed as arguments named after the module's "
        "variables; they are not HCL meta-arguments (count, for_each, depends_on, "
        "provider, lifecycle)"
    )


def _jvm_version_ambiguity_issue(mcq: Dict[str, Any]) -> Optional[str]:
    """A JVM/container heap answer depends on the Java version being stated."""
    question = str(mcq.get("question") or "")
    lowered = question.lower()
    if not re.search(r"\bjvm\b|\bjava\b", lowered):
        return None
    if not re.search(r"oom|outofmemory|heap|container|cgroup", lowered):
        return None
    if re.search(r"\bjava\s*\d+|\bjdk\s*\d+|\b(pre-?java\s*\d+)", lowered):
        return None
    return (
        "JVM container-heap behaviour depends on the Java version (container "
        "awareness changed before/after Java 10), but the stem does not state it"
    )


# Commands that are unambiguously external programs, not shell builtins.  The
# list intentionally excludes dual-nature names such as echo/printf/test, which
# exist both as builtins and as external binaries.
_NON_BUILTIN_SHELL_COMMANDS = {
    "env", "printenv", "grep", "awk", "sed", "find", "xargs", "curl", "wget",
    "sudo", "bash", "sh", "zsh", "dash", "which", "whereis", "nohup",
    "timeout", "tee", "cat", "ls", "cp", "mv", "rm", "mkdir", "chmod",
    "chown", "ps", "top", "df", "du", "tar", "ssh", "scp", "git", "docker",
    "kubectl", "systemctl", "journalctl", "apt", "apt-get", "yum", "dnf",
    "pip", "python", "node", "npm", "make", "gcc", "java", "mvn", "gradle",
}

_SHELL_COMMAND_WORDS = _NON_BUILTIN_SHELL_COMMANDS | {
    "set", "export", "declare", "typeset", "readonly", "unset", "source",
    "alias", "unalias", "cd", "pwd", "echo", "printf", "read", "test",
    "local", "return", "exit", "shift", "trap", "umask", "ulimit", "wait",
    "jobs", "bg", "fg", "kill", "command", "builtin", "exec", "eval",
    "getopts", "hash", "help", "history", "let", "mapfile", "readarray",
    "shopt", "type", "enable", "logout", "suspend", "times", "dirs",
    "pushd", "popd", "disown", "fc", "bind", "complete", "compgen",
    "compopt", "caller", "select", "time", "coproc", "true", "false",
}

_BUILTIN_COUNT_WORDS = {
    "two": 2,
    "three": 3,
    "four": 4,
    "2": 2,
    "3": 3,
    "4": 4,
}


def _distinct_shell_commands(text: str) -> set[str]:
    """Best-effort extraction of command names from one MCQ option."""
    cleaned = re.sub(r"[`'\"()]", " ", str(text or "").lower())
    commands: set[str] = set()
    for part in re.split(r"\s*(?:,|;|\band\b|\n|&)\s*", cleaned):
        tokens = part.strip().split()
        if not tokens:
            continue
        token = tokens[0].lstrip("-").rsplit("/", 1)[-1]
        if token in _SHELL_COMMAND_WORDS:
            commands.add(token)
    return commands


def _shell_builtin_terminology_issue(mcq: Dict[str, Any]) -> Optional[str]:
    """Catches the q_15 false premise: shell *options* called shell builtins.

    The served q_15 asked for "two shell builtins" and required a variable to
    be "safely exported", but its keyed answer was ``set -e and set -u``: one
    builtin used with two options, neither of which exports anything.  A stem
    that miscounts or mislabels shell builtins is wrong even when the intended
    ``set`` flags are recognisable.
    """
    question = str(mcq.get("question") or "")
    lowered = question.lower()
    if not re.search(r"\bbuilt-?in(?:s)?\b", lowered):
        return None
    # Only shell questions: "built-in AWS service" must not be read as a
    # statement about shell builtins.
    if not re.search(r"\b(?:shell|bash|zsh|ksh|dash|script)\b", lowered):
        return None

    options = _option_texts(mcq)
    key = mcq.get("correct_index")
    if (
        not isinstance(key, int)
        or isinstance(key, bool)
        or not 0 <= key < len(options)
    ):
        return None
    answer = options[key]

    count_match = re.search(
        r"\b(two|three|four|2|3|4)\s+(?:shell\s+)?built-?ins?\b", lowered
    )
    if count_match:
        expected = _BUILTIN_COUNT_WORDS[count_match.group(1)]
        commands = _distinct_shell_commands(answer)
        non_builtins = commands & _NON_BUILTIN_SHELL_COMMANDS
        if non_builtins:
            return (
                f"Stem calls these shell builtins, but the keyed answer names "
                f"non-builtin command(s): {', '.join(sorted(non_builtins))}"
            )
        if len(commands) < expected:
            described = ", ".join(sorted(commands)) or "none"
            return (
                f"Stem says '{count_match.group(0)}' but the keyed answer invokes "
                f"{len(commands)} distinct shell command(s) ({described}); shell "
                "options are not separate builtins"
            )

    if re.search(r"\bexport(?:ed|s|ing)?\b", lowered):
        if not re.search(r"\b(?:export|declare|typeset)\b", answer.lower()):
            return (
                "Stem requires an environment variable to be exported, but the "
                "keyed answer uses shell options that do not export variables"
            )
    return None


def validate_mcq_quality(
    mcq: Dict[str, Any],
    expected_difficulty: Optional[str] = None,
) -> List[str]:
    """Deterministic, high-precision checks applied before any LLM review.

    These catch the failures that do not need a model to see: empty or missing
    explanations, a hard tag on a pure recall question, and a resource name
    that contradicts the metric named in the same question.
    """
    errors: List[str] = []

    question = str(mcq.get("question") or "").strip()
    if len(question) < 10:
        errors.append("Question text is too short to be answerable")

    options = mcq.get("options")
    if not isinstance(options, list) or len(options) != 4:
        errors.append(
            "MCQ must have exactly 4 options "
            f"(found {len(options) if isinstance(options, list) else 0})"
        )
    else:
        option_texts = [str(option).strip() for option in options]
        if any(not option for option in option_texts):
            errors.append("MCQ contains an empty option")
        if len({option.lower() for option in option_texts}) != 4:
            errors.append("MCQ options are not distinct")
        correct_index = mcq.get("correct_index")
        if (
            not isinstance(correct_index, int)
            or isinstance(correct_index, bool)
            or not 0 <= correct_index < len(options)
        ):
            errors.append(
                f"MCQ has invalid correct_index {correct_index!r} for "
                f"{len(options)} options"
            )

    explanation = str(mcq.get("explanation") or "").strip()
    if len(explanation) < 15:
        errors.append("Explanation is missing or too short to audit the answer")

    tier = _normalize_difficulty_label(expected_difficulty or mcq.get("difficulty"))
    if tier == "hard":
        recall_issue = _hard_recall_issue(mcq)
        if recall_issue:
            errors.append(recall_issue)

    metric_issue = _metric_resource_issue(mcq)
    if metric_issue:
        errors.append(metric_issue)

    terminology_issue = _terraform_module_variable_issue(mcq)
    if terminology_issue:
        errors.append(terminology_issue)

    builtin_issue = _shell_builtin_terminology_issue(mcq)
    if builtin_issue:
        errors.append(builtin_issue)

    version_issue = _jvm_version_ambiguity_issue(mcq)
    if version_issue:
        errors.append(version_issue)

    return errors


# --------------------------------------------------------------------------
# 5. Pure-Python Structure Validator
# --------------------------------------------------------------------------

def validate_assessment_structure(
    mcqs: List[Dict[str, Any]],
    coding: List[Dict[str, Any]],
) -> Tuple[bool, List[str]]:
    """Pure-Python structure validator that strictly checks:

    - Slot counts: 10 easy, 5 medium, 3 hard MCQs, 2 coding problems (total 20).
    - Points per slot: 10*3 + 5*5 + 3*5 + 12 + 18 = 100 points total.
    - Exactly 4 distinct options per MCQ.
    - Valid correct_index (0, 1, 2, or 3).
    - No 'all of the above' / 'none of the above' / 'both a and b' in any option.
    - No duplicate question texts.
    - No two same-category questions back-to-back in Q1-Q10.
    """
    errors: List[str] = []

    # 1. Total slot counts
    if len(mcqs) != 18:
        errors.append(f"Expected exactly 18 MCQs, got {len(mcqs)}")
    if len(coding) != 2:
        errors.append(f"Expected exactly 2 coding problems, got {len(coding)}")

    if errors:
        return False, errors

    # Check difficulty counts (normalize defensively so an LLM returning
    # "Easy"/"MEDIUM" is not treated as an invalid structure).
    easy_mcqs = [q for q in mcqs if _normalize_difficulty_label(q.get("difficulty")) == "easy"]
    med_mcqs = [q for q in mcqs if _normalize_difficulty_label(q.get("difficulty")) == "medium"]
    hard_mcqs = [q for q in mcqs if _normalize_difficulty_label(q.get("difficulty")) == "hard"]

    if len(easy_mcqs) != 10:
        errors.append(f"Expected exactly 10 easy MCQs (Q1-Q10), got {len(easy_mcqs)}")
    if len(med_mcqs) != 5:
        errors.append(f"Expected exactly 5 medium MCQs (Q11-Q15), got {len(med_mcqs)}")
    if len(hard_mcqs) != 3:
        errors.append(f"Expected exactly 3 hard MCQs (Q16-Q18), got {len(hard_mcqs)}")

    # 2. Points per slot totalling 100
    expected_pts = [3] * 10 + [5] * 5 + [5] * 3
    for i, (q, exp_pt) in enumerate(zip(mcqs, expected_pts), start=1):
        pts = q.get("points")
        if pts != exp_pt:
            errors.append(f"MCQ #{i} has points {pts}, expected {exp_pt}")

    if coding[0].get("points") != 12:
        errors.append(f"Coding Q19 has points {coding[0].get('points')}, expected 12")
    if coding[1].get("points") != 18:
        errors.append(f"Coding Q20 has points {coding[1].get('points')}, expected 18")

    total_points = sum(q.get("points", 0) for q in mcqs) + sum(c.get("points", 0) for c in coding)
    if total_points != 100:
        errors.append(f"Total points sum to {total_points}, expected 100")

    # 3. Exactly 4 distinct options & valid correct_index
    # 4. No 'all/none of the above' phrasing
    # 5. No duplicate question texts
    forbidden_option_patterns = [
        "all of the above", "all of these", "all the above",
        "none of the above", "none of these",
        "both a and b", "both b and c", "both a and c",
        "both a & b", "both b & c", "both a & c",
    ]

    seen_questions = set()
    for i, q in enumerate(mcqs, start=1):
        q_text = str(q.get("question", "")).strip().lower()
        if not q_text:
            errors.append(f"MCQ #{i} has empty question text")
        elif q_text in seen_questions:
            errors.append(f"MCQ #{i} has duplicate question text: '{q_text[:35]}...'")
        else:
            seen_questions.add(q_text)

        options = q.get("options")
        if not isinstance(options, list) or len(options) != 4:
            errors.append(f"MCQ #{i} does not have exactly 4 options (found {len(options) if isinstance(options, list) else 0})")
            continue

        distinct_options = set(str(opt).strip().lower() for opt in options)
        if len(distinct_options) != 4:
            errors.append(f"MCQ #{i} options are not distinct ({len(distinct_options)} unique out of 4)")

        for opt in options:
            opt_lower = str(opt).strip().lower()
            for pattern in forbidden_option_patterns:
                if pattern in opt_lower:
                    errors.append(f"MCQ #{i} contains forbidden option phrasing '{pattern}'")
                    break

        correct_idx = q.get("correct_index")
        if not isinstance(correct_idx, int) or not (0 <= correct_idx <= 3):
            errors.append(f"MCQ #{i} has invalid correct_index {correct_idx}")

    # 6. No two same-category questions back-to-back in Q1-Q10
    q1_q10 = mcqs[:10]
    for i in range(len(q1_q10) - 1):
        cat_curr = str(q1_q10[i].get("topic", "")).strip().lower()
        cat_next = str(q1_q10[i + 1].get("topic", "")).strip().lower()
        if cat_curr and cat_curr == cat_next:
            errors.append(f"Back-to-back same category '{cat_curr}' at slots {i+1} and {i+2}")

    return len(errors) == 0, errors


def interleave_adjacent_topics(mcqs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Rearranges MCQs within each difficulty tier so same topics are not back-to-back."""
    if len(mcqs) <= 1:
        return mcqs

    res = [dict(q) for q in mcqs]
    for i in range(len(res) - 1):
        curr_topic = str(res[i].get("topic", "")).strip().lower()
        next_topic = str(res[i + 1].get("topic", "")).strip().lower()
        curr_diff = res[i].get("difficulty")
        next_diff = res[i + 1].get("difficulty")
        if curr_topic and curr_topic == next_topic and curr_diff == next_diff:
            for j in range(i + 2, len(res)):
                if res[j].get("difficulty") == curr_diff:
                    j_topic = str(res[j].get("topic", "")).strip().lower()
                    if j_topic != curr_topic:
                        res[i + 1], res[j] = res[j], res[i + 1]
                        break
    return res


# --------------------------------------------------------------------------
# 6. MCQ Option Shuffling in Python
# --------------------------------------------------------------------------

def shuffle_mcq_options(mcq: Dict[str, Any], rng: random.Random) -> Dict[str, Any]:
    """Shuffles the 4 MCQ options in Python after validation, updating correct_index."""
    original_options = list(mcq["options"])
    correct_idx = mcq["correct_index"]
    correct_text = original_options[correct_idx]

    indexed = list(enumerate(original_options))
    rng.shuffle(indexed)

    new_options = [opt for _, opt in indexed]
    new_correct_idx = next(i for i, (old_idx, _) in enumerate(indexed) if old_idx == correct_idx)

    mcq_copy = dict(mcq)
    mcq_copy["options"] = new_options
    mcq_copy["correct_index"] = new_correct_idx

    assert mcq_copy["options"][new_correct_idx] == correct_text, "Option shuffle corrupted answer key!"
    return mcq_copy


# --------------------------------------------------------------------------
# 7. Slot Sub-Topic Assignment
# --------------------------------------------------------------------------

def assign_subtopics_per_slot(
    blueprint: Dict[str, Any],
    seed: str,
) -> Dict[str, Any]:
    """Deterministically assigns sub-topics per slot using the candidate seed.

    Ensures Q1-Q10 has 7 domain easy + 3 core CS easy, interleaved with no two
    same-category questions back-to-back.
    """
    seed_int = int(hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8], 16)
    rng = random.Random(seed_int)

    domain_counts = blueprint.get("domain_counts", {})
    # Expand full domain pool respecting exact configured counts (total 15 domain MCQs)
    domain_pool: List[str] = []
    for cat, count in domain_counts.items():
        domain_pool.extend([cat] * max(1, int(count)))

    if not domain_pool:
        domain_pool = ["general_engineering", "system_architecture", "debugging"] * 5

    core_cs = list(blueprint.get("core_cs", ["os_fundamentals", "networking_basics", "dsa_concepts"]))
    if not core_cs:
        core_cs = ["operating_systems", "computer_networks", "data_structures"]

    # Format human-readable topic hints for key technologies so LLM never misses them
    topic_labels = {
        "kubernetes": "Kubernetes (Pods, Deployments, Services, ConfigMaps, Ingress, Pod Lifecycle)",
        "terraform_iac": "Terraform / IaC (HCL syntax, State locking, Resource blocks, Modules, Plan/Apply)",
        "docker": "Docker & Containers (Dockerfile directives, Multi-stage builds, Container networking, Volumes)",
        "cicd_gitops": "CI/CD & GitOps (Pipeline stages, Automated testing, GitHub Actions, ArgoCD/Flux)",
        "cloud_fundamentals": "Cloud Architecture & Services (IAM policies, VPC peering, Object storage, Compute)",
        "linux_bash": "Linux Administration & Bash (Processes, systemd, Permissions, Shell scripting)",
        "networking_http": "Networking & Protocols (TCP/IP, HTTP/HTTPS status codes, DNS, Load balancers)",
        "monitoring": "Observability & Monitoring (Prometheus metrics, Grafana dashboards, Alerting, Logs)",
        "git": "Git Version Control (Branching strategies, Rebase vs Merge, Cherry-pick, Conflict resolution)",
    }

    # Ensure exactly 15 domain questions in the pool
    rng.shuffle(domain_pool)
    if len(domain_pool) < 15:
        mult = (15 // len(domain_pool)) + 1
        domain_pool = (domain_pool * mult)[:15]
    elif len(domain_pool) > 15:
        domain_pool = domain_pool[:15]

    # Map to formatted labels
    formatted_domain = [topic_labels.get(t, t.replace("_", " ").title()) for t in domain_pool]

    # Partition across tiers: 7 to Easy, 5 to Medium, 3 to Hard
    easy_domain_cats = formatted_domain[:7]
    med_cats = formatted_domain[7:12]
    hard_cats = formatted_domain[12:15]

    rng.shuffle(core_cs)
    mult_cs = (3 // len(core_cs)) + 1
    easy_cs_cats = (core_cs * mult_cs)[:3]

    # Interleave so core CS is placed at slots 2, 5, 8 to prevent back-to-back
    interleaved_easy: List[str] = []
    d_idx = 0
    cs_idx = 0
    for slot in range(10):
        if slot in {2, 5, 8} and cs_idx < len(easy_cs_cats):
            cs_label = easy_cs_cats[cs_idx].replace("_", " ").title()
            interleaved_easy.append(f"Core CS: {cs_label}")
            cs_idx += 1
        else:
            interleaved_easy.append(easy_domain_cats[d_idx])
            d_idx += 1

    # 4. Coding themes
    hints = blueprint.get("coding_hints", {})
    theme = blueprint.get("coding_theme", "Algorithms")

    return {
        "easy_subtopics": interleaved_easy,
        "medium_subtopics": med_cats,
        "hard_subtopics": hard_cats,
        "coding_theme": theme,
        "coding_hints": hints,
    }


# --------------------------------------------------------------------------
# 8. Parallel Generation & Multi-Pass Validation
# --------------------------------------------------------------------------

def _generate_mcqs_call(
    role_title: str,
    role_description: str,
    skills_required: List[str],
    subtopics: Dict[str, Any],
    application_id: str,
    models: List[str],
    api_key: Optional[str],
    meta_out: Optional[Dict[str, Any]] = None,
    variation_seed: str = "",
    prior_questions: Optional[List[str]] = None,
) -> Optional[List[Dict[str, Any]]]:
    """Call 1: Synthesizes 18 MCQs with assigned sub-topics."""
    easy_slots = "\n".join(f"  * Slot Q{i+1} [EASY, 3 pts]: {t}" for i, t in enumerate(subtopics["easy_subtopics"]))
    med_slots = "\n".join(f"  * Slot Q{i+11} [MEDIUM, 5 pts]: {t}" for i, t in enumerate(subtopics["medium_subtopics"]))
    hard_slots = "\n".join(f"  * Slot Q{i+16} [HARD, 5 pts]: {t}" for i, t in enumerate(subtopics["hard_subtopics"]))
    skills_str = ", ".join(skills_required) if skills_required else "General Technical and System Engineering Skills"

    prior_block = ""
    if prior_questions:
        recent = "\n".join(f"  - {str(q)[:170]}" for q in prior_questions[:40])
        prior_block = f"""
============================================================
ALREADY ASKED FOR THIS ROLE - DO NOT REPEAT THESE FACTS:
============================================================
{recent}
These were already served to earlier applicants for this role. Do not ask about the same
underlying fact again, even with different wording; pick a different aspect of the assigned
sub-topic.
"""

    prompt = f"""You are an expert technical interviewer creating 18 calibrated multiple-choice questions for: "{role_title}".

DIFFICULTY CALIBRATION (the tag is a contract, not a label):
- EASY (Q1-Q10): identify or recall ONE fact - a command, flag, default behaviour, or definition.
  Example of the required depth: "Which command shows the PID bound to a port?"
- MEDIUM (Q11-Q15): apply ONE rule to a short scenario, where at least two options are
  plausible configurations and the candidate must know which rule decides it.
  Example of the required depth: "A plan wants to replace a resource after a name change - why?"
- HARD (Q16-Q18): diagnose a cause from evidence (a log line, command output, manifest, metric)
  or choose between two defensible trade-offs. A question answerable by recalling a single
  fact is NOT hard. If the slot's sub-topic has no diagnostic angle, ask about failure modes,
  blast radius, recovery order, or why one of two working configurations is safer.

Job Description:
{role_description[:1500]}
Required Skills: {skills_str}
Assessment instance: {variation_seed}
{prior_block}

============================================================
STRICT 18-SLOT SUB-TOPIC ASSIGNMENTS:
============================================================
Q1 to Q10 (10 Easy MCQs, 3 pts each = 30 pts):
{easy_slots}

Q11 to Q15 (5 Medium MCQs, 5 pts each = 25 pts):
{med_slots}

Q16 to Q18 (3 Hard MCQs, 5 pts each = 15 pts):
{hard_slots}

============================================================
RULES FOR OPTIONS & PSYCHOMETRIC INTEGRITY:
============================================================
1. Exactly 4 distinct options per question.
2. Under NO circumstance use "All of the above", "None of the above", "Both A and B", or similar meta-options. Every option must be a concrete technical alternative.
3. Distractors must be plausible engineering misconceptions, not silly jokes.
4. Set correct_index to 0, 1, 2, or 3 depending on which option is genuinely correct.
5. difficulty MUST be one of the lowercase strings: "easy", "medium", or "hard".
6. Freshness: this assessment is generated for one specific candidate. Write original questions for it and avoid the textbook phrasing that recurs in other assessments for this role; prefer concrete production scenarios (incidents, deployments, code review, debugging).
7. Every question must test a DISTINCT underlying fact. When a sub-topic appears in two slots, the second must probe a different aspect (e.g. one about state locking, the other about what a plan output means) - never re-ask the same fact in new words.
8. Every distractor must be a real command, flag, service, or concept an engineer could genuinely choose. Never invent commands or combine unrelated tools (e.g. `netstat -a | chmod +x 8080` is forbidden): a distractor that is obviously absurd silently moves the question down one difficulty band.
9. Vary the position of the correct answer: do not place it first more often than the other positions.
10. Internal consistency: if the stem names a resource or signal (CPU, memory, disk, latency), every metric/query in the stem, options and explanation must measure that same resource. "High CPU" must not be explained by `http_requests_total`.
11. If the answer depends on a version, default, or runtime detail, state that version/detail in the stem (for example "Java 8" vs "Java 17"). Never leave a version-dependent answer ambiguous.
12. The stem itself must be factually and terminologically accurate, not just the keyed option. Do not call something a "meta-argument", "default", or "built-in" unless it actually is.

Return ONLY valid JSON matching McqBatchGenerationOutput."""

    try:
        if is_round2_llm_breaker_open():
            raise LLMExecutionError("Round 2 Gemini circuit breaker open")
        timeout_sec, retry_passes = _round2_call_budget(
            180.0,
            timeout_setting="round2_mcq_generation_timeout_seconds",
        )
        result = call_llm(
            prompt=prompt,
            response_model=McqBatchGenerationOutput,
            models=models,
            # A non-zero temperature is what keeps consecutive assessments for
            # the same role from returning the same two or three questions.
            temperature=0.7,
            purpose="round2_mcq_generation",
            prompt_version=ROUND2_PROMPT_VERSION,
            timeout=timeout_sec,
            per_attempt_timeout=min(45.0, timeout_sec),
            api_key=api_key,
            max_retry_passes=retry_passes,
        )
        record_round2_llm_success()
        parsed = result.to_dict()
        if meta_out is not None:
            meta_out["model_used"] = getattr(result, "model_used", "") or ""
            meta_out["latency_ms"] = getattr(result, "latency_ms", 0)
        return parsed.get("mcqs")
    except Exception as exc:
        if _is_round2_outage_error(exc):
            record_round2_llm_failure(f"round2_mcq_generation: {exc}")
        record_fallback(application_id, role_title, "mcq", "all_mcqs", f"Call 1 MCQ generation failed: {exc}")
        return None


def _answer_mcqs_once(
    mcqs: List[Dict[str, Any]],
    models: List[str],
    api_key: Optional[str],
) -> Dict[str, int]:
    """One blind answering pass. The prompt never includes the author's key."""
    questions_repr = []
    for q in mcqs:
        q_id = q.get("id") or "q_?"
        q_text = q.get("question") or ""
        options = q.get("options") or []
        opts_formatted = "\n".join(f"  [{idx}] {opt}" for idx, opt in enumerate(options))
        questions_repr.append(f"Question ID: {q_id}\nTopic: {q.get('topic', '')}\nQuestion: {q_text}\nOptions:\n{opts_formatted}\n")

    prompt = f"""You are an expert technical evaluator. Answer each of the following technical questions objectively.
For each question, evaluate all 4 options and select the 0-based index (0, 1, 2, or 3) of the single objectively correct answer.
Do not guess. Select the option that is definitively factually and technically correct.
If no option is defensibly correct, return -1 for that question instead of guessing.

Questions:
{'------------------------------------------------------------'.join(questions_repr)}

Return ONLY valid JSON matching McqValidationOutput."""

    if is_round2_llm_breaker_open():
        raise LLMExecutionError("Round 2 Gemini circuit breaker open")
    timeout_sec, retry_passes = _round2_call_budget(30.0)
    try:
        result = call_llm(
            prompt=prompt,
            response_model=McqValidationOutput,
            models=models,
            temperature=0.0,
            purpose="round2_mcq_validation",
            prompt_version=ROUND2_PROMPT_VERSION,
            timeout=timeout_sec,
            api_key=api_key,
            max_retry_passes=retry_passes,
        )
        record_round2_llm_success()
    except Exception as exc:
        if _is_round2_outage_error(exc):
            record_round2_llm_failure(f"round2_mcq_validation: {exc}")
        raise
    parsed = result.to_dict()
    answers = parsed.get("answers") or []
    return {
        str(a.get("id")): int(a.get("selected_index", -1))
        for a in answers
        if isinstance(a, dict)
    }


def _validate_mcqs_call(
    mcqs: List[Dict[str, Any]],
    role_title: str,
    application_id: str,
    models: List[str],
    api_key: Optional[str],
) -> Dict[str, int]:
    """Call 3: independent answer pass, retried for any unanswered question.

    A missing answer is not proof that a question is wrong, but the gate is
    fail-closed: the caller treats a missing ID as a rejection.  Retrying only
    the missing IDs keeps one transient parse failure from sending a whole
    package to the bank.
    """
    try:
        answers = _answer_mcqs_once(mcqs, models, api_key)
    except Exception as exc:
        logger.warning("MCQ validation pass failed for app %s: %s", application_id, exc)
        answers = {}

    missing = [q for q in mcqs if str(q.get("id")) not in answers]
    # Retry even when the first call returned nothing at all.  The old
    # ``len(missing) < len(mcqs)`` guard skipped the retry on a total failure,
    # sending every question straight to the bank after one transient error.
    deadline = _get_round2_deadline()
    within_budget = deadline is None or (deadline - time.monotonic()) > 2.0
    if missing and not is_round2_llm_breaker_open() and within_budget:
        try:
            answers.update(_answer_mcqs_once(missing, models, api_key))
        except Exception as exc:
            logger.warning(
                "MCQ validation retry for %d unanswered question(s) failed for app %s: %s",
                len(missing),
                application_id,
                exc,
            )
    return answers


def _coerce_confidence(value: Any) -> float:
    if isinstance(value, str):
        label = value.strip().lower()
        if label in {"high", "very high"}:
            return 0.9
        if label in {"medium", "moderate"}:
            return 0.65
        if label == "low":
            return 0.3
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return 0.0
    if confidence > 1.0:
        confidence = confidence / 100.0
    return max(0.0, min(1.0, confidence))


def _difficulty_vote_label(value: Any) -> str:
    """Strict reviewer difficulty vote: no default tier.

    ``_normalize_difficulty_label`` intentionally maps unknown labels to
    "medium" for author-provided difficulty.  Using it here meant a reviewer
    that never voted still counted as a medium vote and could pass a medium
    slot, so the gate needs a stricter reading.
    """
    label = str(value or "").strip().lower()
    return label if label in {"easy", "medium", "hard"} else ""


def _coerce_experience_years(value: Any) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    match = re.search(r"\d+(?:\.\d+)?", str(value or ""))
    if not match:
        return 99.0  # fail closed: an unparseable estimate is not evidence
    low = float(match.group())
    # "1-2 years" should be treated as the upper end, not the lower.
    range_match = re.search(r"(\d+(?:\.\d+)?)\s*[-–]\s*(\d+(?:\.\d+)?)", str(value))
    if range_match:
        low = max(low, float(range_match.group(2)))
    return low


def _review_mcqs_once(
    mcqs: List[Dict[str, Any]],
    role_title: str,
    role_description: str,
    skills_required: List[str],
    models: List[str],
    api_key: Optional[str],
    meta_out: Optional[Dict[str, Any]] = None,
) -> Dict[str, Dict[str, Any]]:
    """One independent content-review pass with the author's key visible."""
    skills_str = ", ".join(skills_required) if skills_required else "General engineering"
    sections = []
    for q in mcqs:
        q_id = str(q.get("id") or "q_?")
        options = _option_texts(q)
        opts_formatted = "\n".join(f"  [{idx}] {opt}" for idx, opt in enumerate(options))
        key = q.get("correct_index")
        try:
            key_text = options[int(key)] if isinstance(key, int) and 0 <= int(key) < len(options) else "INVALID"
        except (TypeError, ValueError):
            key_text = "INVALID"
        sections.append(
            f"Question ID: {q_id}\n"
            f"Assigned topic: {q.get('topic')}\n"
            f"Question: {q.get('question')}\n"
            f"Options:\n{opts_formatted}\n"
            f"Author's key: [{key}] {key_text}\n"
            f"Author's explanation: {q.get('explanation')}\n"
        )

    prompt = f"""You are an independent technical quality reviewer for a {role_title} assessment.
Review every question below. The author's key and explanation are shown, but do not assume they are correct.

For EACH question decide:
1. Is the author's key the only defensibly correct option? If the key is wrong, issue_type=factual_error.
2. Could a second option also be correct, or is the stem ambiguous? issue_type=multiple_correct or ambiguity.
3. Is the stem itself technically accurate - not just the keyed option? Reject a false premise,
   wrong terminology, or a claim the options cannot satisfy (issue_type=factual_error). A stem
   that mislabels a concept is wrong even when the intended answer is recognisable.
4. Does the stem contradict its own options or explanation - a named metric, command, version,
   unit, service or status code that measures/does something else? issue_type=internal_inconsistency.
   Also check that the scenario's stated cause and the keyed action actually address each other.
   If the stem assumes shared mutable state the named platform does not share (for example,
   hosted GitHub Actions jobs get isolated workspaces, so concurrent runs do not edit the same
   temporary files), or the keyed action cannot produce the effect the stem claims, reject it
   as internal_inconsistency or factual_error.
5. Does the answer depend on a version, default or runtime detail the stem does not state
   (for example JVM heap behaviour before vs after container awareness)? issue_type=ambiguity.
6. Does the explanation explain a different option or misstate the key? issue_type=wrong_explanation.
7. Judge the difficulty yourself from the question itself. You are deliberately
   NOT told the author's requested difficulty, so do not assume one or infer it
   from the slot topic. Vote only on what the question actually requires:
   easy = one fact, command, default or definition;
   medium = apply one rule to a short scenario;
   hard = diagnose a cause from evidence (log/command output/metric/manifest) or weigh a real trade-off.
   A single-fact recall question is not hard, however it was labelled.
8. Is it within the advertised Cloud/DevOps role and answerable by someone with 0-3 years?
   If it needs specialist depth beyond that band, issue_type=off_role.

Rules:
- Return one review for EVERY question ID. Do not omit questions.
- verdict must be "accept" or "reject". Reject whenever any issue above is present.
- issue_type must be one of: none, factual_error, ambiguity, internal_inconsistency,
  wrong_explanation, difficulty_mismatch, off_role, multiple_correct.
- difficulty_vote must be "easy", "medium" or "hard".
- minimum_experience_years is your estimate of the experience needed to answer reliably (0-10).
- confidence is 0.0-1.0. If you are unsure, lower the confidence; low confidence is rejected downstream.
- Quote the exact contradicting text in reason. Be specific, not generic.

Role description:
{role_description[:1200]}
Required skills: {skills_str}

Questions:
{'============================================================'.join(sections)}

Return ONLY valid JSON matching McqReviewOutput."""

    if is_round2_llm_breaker_open():
        raise LLMExecutionError("Round 2 Gemini circuit breaker open")
    timeout_sec, retry_passes = _round2_call_budget(30.0)
    try:
        result = call_llm(
            prompt=prompt,
            response_model=McqReviewOutput,
            models=models,
            temperature=0.0,
            purpose="round2_mcq_content_review",
            prompt_version=ROUND2_PROMPT_VERSION,
            timeout=timeout_sec,
            api_key=api_key,
            max_retry_passes=retry_passes,
        )
        record_round2_llm_success()
    except Exception as exc:
        if _is_round2_outage_error(exc):
            record_round2_llm_failure(f"round2_mcq_content_review: {exc}")
        raise
    if meta_out is not None:
        meta_out["model_used"] = getattr(result, "model_used", "") or ""
    parsed = result.to_dict()
    reviews: Dict[str, Dict[str, Any]] = {}
    for item in parsed.get("reviews") or []:
        if not isinstance(item, dict):
            continue
        q_id = str(item.get("id") or "").strip()
        # A review with no id cannot be tied to a question.  Dropping it makes
        # the gate see "no verdict" for every question, which is fail-closed;
        # defaulting the id to q_1 would approve the wrong question instead.
        if not q_id:
            logger.warning("Ignoring MCQ review with no question id")
            continue
        reviews[q_id] = {
            **item,
            "id": q_id,
            "confidence": _coerce_confidence(item.get("confidence")),
            "minimum_experience_years": _coerce_experience_years(
                item.get("minimum_experience_years")
            ),
            "verdict": str(item.get("verdict") or "reject"),
            "issue_type": str(item.get("issue_type") or "invalid").strip().lower(),
            "difficulty_vote": _difficulty_vote_label(item.get("difficulty_vote")),
        }
    return reviews


def _review_mcqs_call(
    mcqs: List[Dict[str, Any]],
    role_title: str,
    role_description: str,
    skills_required: List[str],
    application_id: str,
    models: List[str],
    api_key: Optional[str],
    meta_out: Optional[Dict[str, Any]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Runs the content review and retries only the questions it missed."""
    try:
        reviews = _review_mcqs_once(
            mcqs, role_title, role_description, skills_required, models, api_key, meta_out
        )
    except Exception as exc:
        logger.warning("MCQ content review failed for app %s: %s", application_id, exc)
        reviews = {}

    missing = [q for q in mcqs if str(q.get("id")) not in reviews]
    # Retry even when the whole call failed, not only a partial response: one
    # transient failure used to send every question straight to the bank.
    deadline = _get_round2_deadline()
    within_budget = deadline is None or (deadline - time.monotonic()) > 2.0
    if missing and not is_round2_llm_breaker_open() and within_budget:
        try:
            reviews.update(
                _review_mcqs_once(
                    missing,
                    role_title,
                    role_description,
                    skills_required,
                    models,
                    api_key,
                    meta_out,
                )
            )
        except Exception as exc:
            logger.warning(
                "MCQ content review retry for %d question(s) failed for app %s: %s",
                len(missing),
                application_id,
                exc,
            )
    return reviews


def _regenerate_mcq_slots_call(
    rejected_specs: List[Dict[str, Any]],
    role_title: str,
    role_description: str,
    skills_required: List[str],
    models: List[str],
    api_key: Optional[str],
    meta_out: Optional[Dict[str, Any]] = None,
) -> Optional[List[Dict[str, Any]]]:
    """Rewrites only the rejected MCQ slots, including the reviewer's reasons.

    Keeping accepted questions and repairing the failed slots avoids the old
    all-or-nothing behaviour where one bad question forced the entire package
    onto the static bank.
    """
    if not rejected_specs:
        return []

    specs = []
    has_hard_slot = False
    attempt_number = 1
    for spec in rejected_specs:
        diff = str(spec.get("difficulty") or "").strip().lower()
        if diff == "hard":
            has_hard_slot = True
        try:
            attempt_number = max(attempt_number, int(spec.get("attempt_number") or 1))
        except (TypeError, ValueError):
            pass
        prev_q = str(spec.get("previous_question") or "").strip()
        prev_line = (
            f"Previously rejected question (discard this scenario; do NOT rephrase it):\n  {prev_q[:280]}\n"
            if prev_q
            else ""
        )
        specs.append(
            f"Slot: {spec.get('slot')}\n"
            f"Required difficulty: {spec.get('difficulty')}\n"
            f"Assigned sub-topic: {spec.get('topic')}\n"
            f"{prev_line}"
            f"Rejection reasons:\n"
            + "\n".join(f"  - {reason}" for reason in (spec.get("issues") or []))
            + "\n"
        )
    skills_str = ", ".join(skills_required) if skills_required else "General engineering"
    hard_guidance = (
        "\nHARD SLOT REQUIREMENT:\n"
        "- A generic 'how/what/why does X work' configuration question will be downgraded to MEDIUM and rejected.\n"
        "- Every HARD stem MUST present concrete diagnostic evidence (for example: an error/log line, exit code, "
        "command/`terraform plan`/YAML/SQL snippet, or conflicting metric readout) OR force a multi-constraint "
        "production failure trade-off where only one option resolves the root cause.\n"
        if has_hard_slot
        else ""
    )

    prompt = f"""You are repairing multiple-choice questions that failed an independent quality review for a {role_title} assessment.

Rewrite ONLY the rejected slots below. For each slot:
- Keep the SAME id and the SAME difficulty. The difficulty tag is a contract.
- Fix every rejection reason listed for that slot. Do not merely reword the old question.
- EASY = one fact/command/default/definition. MEDIUM = apply one rule to a scenario.
  HARD = diagnose a root cause from evidence (log, CLI/plan output, manifest, metric, or code snippet) or weigh a real failure trade-off; not single-rule recall.
- Use exactly 4 distinct concrete technical options. No "all/none/both of the above".
- Make sure the stem, every option, the key and the explanation describe the same
  resource, metric, command, version and unit. If the stem names a signal, the query
  must actually measure that signal.
- Set correct_index to the genuinely correct option.
- Explain why the key is correct and why the closest distractor is wrong.
{hard_guidance}
Role description:
{role_description[:1200]}
Required skills: {skills_str}

Rejected slots:
{chr(10).join(specs)}

Return ONLY valid JSON matching McqBatchGenerationOutput."""

    rewrite_temp = 0.4 if attempt_number <= 1 else 0.6

    try:
        if is_round2_llm_breaker_open():
            raise LLMExecutionError("Round 2 Gemini circuit breaker open")
        timeout_sec, retry_passes = _round2_call_budget(90.0)
        result = call_llm(
            prompt=prompt,
            response_model=McqBatchGenerationOutput,
            models=models,
            temperature=rewrite_temp,
            purpose="round2_mcq_rewrite",
            prompt_version=ROUND2_PROMPT_VERSION,
            timeout=timeout_sec,
            per_attempt_timeout=min(45.0, timeout_sec),
            api_key=api_key,
            max_retry_passes=retry_passes,
        )
        record_round2_llm_success()
        parsed = result.to_dict()
        if meta_out is not None:
            meta_out["model_used"] = getattr(result, "model_used", "") or ""
        # ``call_llm`` normally validates against the same schema, but this
        # function is also the last line of defence for a provider/client that
        # returns a raw dict. Drop malformed items instead of letting one
        # incomplete object consume a rejected slot.
        valid_items: List[Dict[str, Any]] = []
        for item in parsed.get("mcqs") or []:
            if not isinstance(item, dict):
                continue
            try:
                valid_items.append(
                    McqQuestionItem.model_validate(item).model_dump()
                )
            except ValidationError as exc:
                logger.warning(
                    "MCQ rewrite dropped a malformed question: %s",
                    exc.errors()[0].get("msg", "invalid question"),
                )
        return valid_items
    except Exception as exc:
        if _is_round2_outage_error(exc):
            record_round2_llm_failure(f"round2_mcq_rewrite: {exc}")
        logger.warning("MCQ rewrite pass failed: %s", exc)
        return None


def _evaluate_mcq_gate(
    mcqs: List[Dict[str, Any]],
    requested_tiers: Dict[str, str],
    blind_map: Dict[str, int],
    review_map: Dict[str, Dict[str, Any]],
    evidence_out: Optional[List[Dict[str, Any]]] = None,
    evidence_pass: str = "",
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Fail-closed gate: accept only questions that pass every layer.

    A question is accepted only when:
    - its slot tier is explicitly known,
    - deterministic checks pass,
    - the blind answerer answered and matched the author's key,
    - the content reviewer explicitly accepted it with ``issue_type=none``,
    - the reviewer independently voted the slot's difficulty,
    - the estimated experience requirement is inside the 0-3 year band,
    - reviewer confidence is at least 0.5.

    Every field is read without a permissive fallback.  In particular, a
    missing ``issue_type`` is not "none", and a missing difficulty vote is not
    "medium"; both omissions previously let a malformed review pass a medium
    slot.
    """
    accepted: List[Dict[str, Any]] = []
    rejections: List[Dict[str, Any]] = []

    for mcq in mcqs:
        q_id = str(mcq.get("id") or "")
        tier = str(requested_tiers.get(q_id) or "").strip().lower()
        issues: List[str] = []
        deterministic_issues: List[str] = []

        if not q_id:
            deterministic_issues.append("Question has no id (fail-closed)")
        if tier not in {"easy", "medium", "hard"}:
            deterministic_issues.append(
                f"No requested difficulty tier for slot '{q_id or '?'}' (fail-closed)"
            )
        if q_id:
            deterministic_issues.extend(validate_mcq_quality(mcq, tier or None))
        issues.extend(deterministic_issues)
        stage = "deterministic"

        blind = blind_map.get(q_id) if q_id else None
        author_key = mcq.get("correct_index")
        blind_match: Optional[bool] = None
        if blind is not None:
            blind_match = (
                isinstance(author_key, int)
                and not isinstance(author_key, bool)
                and blind == author_key
            )
        if not issues:
            stage = "blind_validation"
            if blind is None:
                issues.append("Blind answer pass returned no answer (fail-closed)")
            elif not blind_match:
                issues.append(
                    f"Blind answer selected option {blind} but the author key is {author_key}"
                )

        review = (review_map.get(q_id) or {}) if q_id else {}
        review_evidence: Optional[Dict[str, Any]] = None
        if review:
            verdict = str(review.get("verdict") or "reject").strip().lower()
            issue_type = str(review.get("issue_type") or "").strip().lower()
            reason = str(review.get("reason") or "").strip()
            difficulty_vote = _difficulty_vote_label(review.get("difficulty_vote"))
            min_years = _coerce_experience_years(
                review.get("minimum_experience_years")
            )
            confidence = _coerce_confidence(review.get("confidence"))
            review_evidence = {
                "verdict": verdict,
                "issue_type": issue_type,
                "difficulty_vote": difficulty_vote,
                "minimum_experience_years": min_years,
                "confidence": confidence,
                "reason": reason[:500],
            }

            if not issues:
                stage = "content_review"
                if verdict != "accept" or issue_type != "none":
                    issues.append(
                        f"Reviewer rejected ({issue_type or 'unspecified'}): "
                        f"{reason or 'no reason supplied'}"
                    )
                elif difficulty_vote != tier:
                    issues.append(
                        f"Reviewer voted '{difficulty_vote}' for a {tier} slot"
                    )
                elif min_years > 3:
                    issues.append(
                        f"Reviewer estimated {min_years:g} years of experience, above the 0-3 band"
                    )
                elif confidence < 0.5:
                    issues.append(
                        f"Reviewer confidence {confidence:.2f} is below the 0.50 threshold"
                    )
        elif not issues:
            stage = "content_review"
            issues.append("Content review returned no verdict (fail-closed)")

        if evidence_out is not None:
            evidence_out.append(
                {
                    "pass": evidence_pass,
                    "slot": q_id,
                    "tier": tier,
                    "stage": stage,
                    "deterministic_issues": [
                        str(issue)[:300] for issue in deterministic_issues[:5]
                    ],
                    "author_key": author_key,
                    "blind_answer": blind,
                    "blind_match": blind_match,
                    "review": review_evidence,
                    "issues": [str(issue)[:300] for issue in issues[:5]],
                    "accepted": not issues,
                }
            )

        if issues:
            rejections.append(
                {
                    "slot": q_id,
                    "stage": stage,
                    "issues": issues,
                    "issue_type": (review_evidence or {}).get("issue_type", ""),
                    "difficulty_vote": (review_evidence or {}).get("difficulty_vote", ""),
                    "minimum_experience_years": (review_evidence or {}).get(
                        "minimum_experience_years"
                    ),
                    "confidence": (review_evidence or {}).get("confidence"),
                    "reason": (review_evidence or {}).get("reason", ""),
                }
            )
        else:
            accepted.append(mcq)

    return accepted, rejections


_CODING_MEDIUM_PATTERNS = (
    "two pointers",
    "stack",
    "intervals",
    "greedy",
    "graph/tree traversal",
)

_PATTERN_MARKERS = {
    "intervals": (
        "interval",
        "overlap",
        "merge",
        "maintenance window",
        "booking window",
        "parallel start",
    ),
    "stack": (
        "stack",
        "parenthes",
        "bracket",
        "nested tag",
        "html tag",
        "jsx",
        "canonical path",
    ),
    "two pointers": (
        "two pointer",
        "two-pointer",
        "palindrome",
        "sorted array",
        "pair sum",
    ),
    "greedy": (
        "greedy",
        "minimum number of",
        "maximum number of",
        "scheduling",
        "job sequencing",
    ),
    "graph/tree traversal": (
        "graph",
        "tree",
        "traversal",
        "dependency graph",
        "topological",
        "cycle",
    ),
}


def _evaluate_preaudited_bank_candidates(
    mcqs: List[Dict[str, Any]],
    requested_tiers: Dict[str, str],
    evidence_out: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Deterministically verifies static-bank MCQs with zero LLM calls.

    Bank questions are curated and audited in code. When Gemini is unavailable
    or a slot falls back to the bank, running blind/review LLM checks against
    the bank would defeat outage resilience and prolong candidate stalls. We
    still fail closed on tier mismatches or any deterministic quality error
    and never promote a medium item to hard.
    """
    accepted: List[Dict[str, Any]] = []
    rejections: List[Dict[str, Any]] = []

    for mcq in mcqs:
        q_id = str(mcq.get("id") or "")
        tier = str(requested_tiers.get(q_id) or "").strip().lower()
        item_tier = _normalize_difficulty_label(mcq.get("difficulty"))
        issues: List[str] = []

        if not q_id:
            issues.append("Bank question has no id (fail-closed)")
        if tier not in {"easy", "medium", "hard"}:
            issues.append(f"No requested difficulty tier for slot '{q_id or '?'}'")
        elif item_tier != tier:
            issues.append(
                f"Bank question difficulty '{item_tier}' does not match slot tier '{tier}'"
            )
        if q_id and not issues:
            issues.extend(validate_mcq_quality(mcq, tier))

        author_key = mcq.get("correct_index")
        review_evidence = {
            "verdict": "accept" if not issues else "reject",
            "issue_type": "none" if not issues else "deterministic",
            "difficulty_vote": item_tier or tier,
            "minimum_experience_years": 2.0,
            "confidence": 1.0 if not issues else 0.0,
            "reason": (
                "Pre-audited static bank item verified deterministically without Gemini."
                if not issues
                else "; ".join(issues[:3])
            ),
        }
        if evidence_out is not None:
            evidence_out.append(
                {
                    "pass": "bank",
                    "slot": q_id,
                    "tier": tier,
                    "stage": "preaudited_bank",
                    "preaudited_bank": True,
                    "deterministic_issues": [str(i)[:300] for i in issues[:5]],
                    "author_key": author_key,
                    "blind_answer": None,
                    "blind_match": None,
                    "review": review_evidence,
                    "issues": [str(i)[:300] for i in issues[:5]],
                    "accepted": not issues,
                }
            )
        if issues:
            rejections.append(
                {
                    "slot": q_id,
                    "stage": "preaudited_bank",
                    "issues": issues,
                    "issue_type": "deterministic",
                    "difficulty_vote": item_tier,
                    "minimum_experience_years": None,
                    "confidence": 0.0,
                    "reason": "; ".join(issues[:3]),
                }
            )
        else:
            accepted.append(mcq)

    return accepted, rejections


def _escalated_rewrite_models(
    unique_models: List[str],
    review_models: Optional[List[str]] = None,
) -> List[str]:
    """Prioritizes non-lite models first when earlier rewrite attempts stayed rejected."""
    combined: List[str] = []
    for name in [*(unique_models or []), *(review_models or [])]:
        clean = str(name or "").strip()
        if clean and clean not in combined:
            combined.append(clean)
    stronger = [m for m in combined if "lite" not in m.lower()]
    lighter = [m for m in combined if "lite" in m.lower()]
    return stronger + lighter or combined


def _select_medium_pattern(
    prior_questions: Optional[List[str]],
    variation_seed: str,
) -> tuple[str, List[str]]:
    """Rotates Challenge 2's pattern and avoids patterns already served.

    The static prompt used to name intervals first and the domain hint usually
    suggested overlapping windows, so ``code_2`` was almost always an interval
    merge. Rotating from the per-instance seed makes different candidates get
    different patterns, and excluding patterns found in prior stems stops a
    reconduct from repeating the attempt it replaces.
    """
    text = " ".join(str(item) for item in (prior_questions or [])).lower()
    coding_stems = [
        str(item)
        for item in (prior_questions or [])
        if str(item).lower().startswith("[coding")
    ]
    if coding_stems:
        text = " ".join(coding_stems).lower()
    excluded = [
        pattern
        for pattern, markers in _PATTERN_MARKERS.items()
        if any(marker in text for marker in markers)
    ]
    candidates = [p for p in _CODING_MEDIUM_PATTERNS if p not in excluded]
    if not candidates:
        candidates = list(_CODING_MEDIUM_PATTERNS)
    digest = hashlib.sha256((variation_seed or "coding").encode("utf-8")).hexdigest()
    chosen = candidates[int(digest[:8], 16) % len(candidates)]
    return chosen, excluded


def _generate_coding_call(
    role_title: str,
    role_description: str,
    skills_required: List[str],
    subtopics: Dict[str, Any],
    application_id: str,
    models: List[str],
    api_key: Optional[str],
    meta_out: Optional[Dict[str, Any]] = None,
    variation_seed: str = "",
    prior_questions: Optional[List[str]] = None,
    retry_feedback: Optional[str] = None,
) -> Optional[List[Dict[str, Any]]]:
    """Call 2: Synthesizes 2 coding challenges with function signature specs and Python reference solutions."""
    theme = subtopics.get("coding_theme", "Algorithms")
    hints = subtopics.get("coding_hints", {})

    prior_lines = ""
    if prior_questions:
        recent = [str(item).strip() for item in prior_questions if str(item).strip()]
        if recent:
            prior_lines = (
                "\nPREVIOUSLY SERVED QUESTIONS FOR THIS ROLE (do not reuse their scenario, "
                "function name, data shape, or core task):\n"
                + "\n".join(f"- {item[:220]}" for item in recent[-50:])
                + "\n"
            )
    retry_lines = ""
    if retry_feedback:
        retry_lines = (
            "\nRETRY FEEDBACK (your previous generation for this request was rejected; "
            "fix every issue below):\n"
            f"{retry_feedback.strip()[:1600]}\n"
        )

    medium_pattern, excluded_patterns = _select_medium_pattern(
        prior_questions, variation_seed
    )
    excluded_patterns_line = ", ".join(excluded_patterns) if excluded_patterns else "none"

    prompt = f"""You are an expert technical interviewer designing 2 Applied Domain DSA coding challenges for: "{role_title}".

DIFFICULTY CALIBRATION:
- CHALLENGE 1 (easy, 12 pts): one clear pass over the input - parsing, counting, filtering, a hash map lookup.
- CHALLENGE 2 (medium, 18 pts): a real algorithmic choice where a naive nested loop would be
  too slow or too complex.

Domain Theme: {theme}
Assessment instance: {variation_seed}
Write an original scenario for this instance instead of the most common textbook version of the theme.
{prior_lines}{retry_lines}
DIVERSITY REQUIREMENTS:
- The two challenges must use different patterns and different input shapes.
- Do not repeat a scenario, function name, or exact task that has already been served for this role.
- Challenge 2 must use {medium_pattern}; do not use {excluded_patterns_line} for Challenge 2.

============================================================
CHALLENGE 1 (Slot Q19: Easy = 12 pts):
============================================================
Focus: {hints.get('q19_easy', 'Array or Hash Map log parsing/filtering')}
Allowed Patterns: Arrays, Strings, Hash Maps.

============================================================
CHALLENGE 2 (Slot Q20: Medium = 18 pts):
============================================================
Scenario inspiration: {hints.get('q20_medium', 'Intervals, Greedy, Stack, or Two Pointers')}
REQUIRED PATTERN: {medium_pattern}. Keep the domain scenario, but express it with this pattern.
Patterns to avoid in this attempt: {excluded_patterns_line}.
Do NOT default to sliding window.
The pattern and scenario must differ from Challenge 1.

============================================================
SPECIFICATION REQUIREMENTS:
============================================================
For each challenge, provide:
1. id: "code_1" or "code_2"
2. title & description: Concrete engineering problem statement.
3. difficulty: "easy" or "medium"
4. points: 12 or 18
5. signature:
   - function_name: Clear identifier in camelCase or snake_case (e.g. parseLogAnomalies).
   - parameters: List of objects with "name" and "type" (types: "int", "str", "bool", "list[int]", "list[str]").
   - return_type: One of "int", "str", "bool", "list[int]", "list[str]".
   - order_matters: boolean.
   - TYPE CONTRACT: These five types are the only supported types, and every declared type MUST match the values in base_test_cases.
     For interval, range, or pair data, use TWO parallel list[int] parameters (e.g. "starts" and "ends") or one flat list[int].
     If the result is a list of pairs, return a flat list[int] (e.g. [start1, end1, start2, end2]) or a scalar count.
     Never declare list[str] or any nested list type for numeric pairs, and never put nested lists or integer pairs into a list[str] parameter.
6. reference_solution: Complete, correct, executable Python 3 implementation.
7. examples: 2-3 clear examples with input, output, explanation.
8. base_test_cases: 3-5 core functional input arguments (e.g. {{"description": "...", "input": [...]}}).
   Each "input" must be a list of arguments matching the declared parameters exactly.
   Do NOT write large scale inputs; boundary and scale inputs are generated automatically in Python.
   The suite must distinguish a real solution from a no-op: include at least one case whose
   correct result is non-default and at least one whose correct result is the default for the
   return type (0, "", [], false). If your constraints make a default result impossible,
   reformulate the problem so an empty selection or no-match outcome is valid, and state
   exactly what that outcome returns.
9. SPECIFICATION FIDELITY (a violation makes the problem unusable):
   - Every constraint you state must be satisfiable and must hold for every base_test_case
     (length bounds, value ranges, ordering, string format).
   - If more than one correct answer can exist, state an explicit deterministic tie-break in
     the description (e.g. "return the smallest IP") and implement exactly that. The grader
     compares returned values exactly; "return any one" is not gradeable.
   - If the task selects a best/worst record and no record can qualify, state the exact value
     returned in that case (for example "" or -1) and make the reference solution return it.
     An example or test case that expects an empty value without that rule is a contradiction.
   - The input format described in the text and examples must match base_test_cases exactly in
     shape. If entries are full request lines like "10.0.0.5 - GET /api/health 502", describe
     them that way - never as "[IP] - [STATUS]".
   - The reference solution must be correct for every input that satisfies your stated
     constraints, including the smallest and largest allowed sizes.

Return ONLY valid JSON matching CodingBatchGenerationOutput."""

    try:
        if is_round2_llm_breaker_open():
            raise LLMExecutionError("Round 2 Gemini circuit breaker open")
        timeout_sec, retry_passes = _round2_call_budget(30.0)
        result = call_llm(
            prompt=prompt,
            response_model=CodingBatchGenerationOutput,
            models=models,
            temperature=0.7,
            purpose="round2_coding_generation",
            prompt_version=ROUND2_PROMPT_VERSION,
            timeout=timeout_sec,
            api_key=api_key,
            max_retry_passes=retry_passes,
        )
        record_round2_llm_success()
        parsed = result.to_dict()
        if meta_out is not None:
            meta_out["model_used"] = getattr(result, "model_used", "") or ""
            meta_out["latency_ms"] = getattr(result, "latency_ms", 0)
        return parsed.get("problems")
    except Exception as exc:
        if _is_round2_outage_error(exc):
            record_round2_llm_failure(f"round2_coding_generation: {exc}")
        record_fallback(application_id, role_title, "coding", "all_coding", f"Call 2 Coding generation failed: {exc}")
        return None


def generate_dynamic_assessment_parallel(
    role_title: str,
    role_description: str,
    skills_required: List[str],
    application_id: str,
    blueprint: Dict[str, Any],
    fallback_mcq_provider: Any,
    fallback_coding_provider: Any,
    candidate_name: str = "",
    prior_question_stems: Optional[List[str]] = None,
    carryover_state: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    """Runs parallel Call 1 (MCQs) and Call 2 (Coding), validates with Call 3 and code_runner,

    substitutes failed slots from bank fallback, and validates final structure.
    """
    settings = get_settings()
    api_key = settings.gemini_api_key
    unique_models: List[str] = settings.gemini_model_list

    seed_str = f"{application_id}_{role_title}"
    # A short per-instance token makes consecutive prompts differ without
    # leaking the application id into the model prompt.
    variation_token = hashlib.sha256(seed_str.encode("utf-8")).hexdigest()[:12]
    subtopics = assign_subtopics_per_slot(blueprint, seed_str)
    seed_int = int(hashlib.sha256(seed_str.encode("utf-8")).hexdigest()[:8], 16)
    rng = random.Random(seed_int)

    budget_seconds = max(
        15.0,
        float(getattr(settings, "round2_generation_budget_seconds", 420.0) or 420.0),
    )
    budget_deadline = time.monotonic() + budget_seconds

    # 1. Run Call 1 and Call 2 in parallel unless the Gemini circuit breaker
    # is already open (serve pre-audited static bank immediately with 0 LLM wait).
    raw_mcqs: Optional[List[Dict[str, Any]]] = None
    raw_coding: Optional[List[Dict[str, Any]]] = None
    mcq_meta: Dict[str, Any] = {}
    coding_meta: Dict[str, Any] = {}

    prev_deadline = _set_round2_deadline(budget_deadline)
    try:
        return _generate_dynamic_assessment_with_budget(
            role_title=role_title,
            role_description=role_description,
            skills_required=skills_required,
            application_id=application_id,
            blueprint=blueprint,
            fallback_mcq_provider=fallback_mcq_provider,
            fallback_coding_provider=fallback_coding_provider,
            prior_question_stems=prior_question_stems,
            settings=settings,
            api_key=api_key,
            unique_models=unique_models,
            seed_str=seed_str,
            variation_token=variation_token,
            subtopics=subtopics,
            rng=rng,
            budget_deadline=budget_deadline,
            raw_mcqs=raw_mcqs,
            raw_coding=raw_coding,
            mcq_meta=mcq_meta,
            coding_meta=coding_meta,
            carryover_state=carryover_state,
        )
    finally:
        _set_round2_deadline(prev_deadline)


def _generate_dynamic_assessment_with_budget(
    *,
    role_title: str,
    role_description: str,
    skills_required: List[str],
    application_id: str,
    blueprint: Dict[str, Any],
    fallback_mcq_provider: Any,
    fallback_coding_provider: Any,
    prior_question_stems: Optional[List[str]],
    settings: Any,
    api_key: Optional[str],
    unique_models: List[str],
    seed_str: str,
    variation_token: str,
    subtopics: Dict[str, Any],
    rng: random.Random,
    budget_deadline: float,
    raw_mcqs: Optional[List[Dict[str, Any]]],
    raw_coding: Optional[List[Dict[str, Any]]],
    mcq_meta: Dict[str, Any],
    coding_meta: Dict[str, Any],
    carryover_state: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    carry = carryover_state if isinstance(carryover_state, dict) else {}
    carried_mcqs_by_slot: Dict[int, Dict[str, Any]] = {}
    for k, v in (carry.get("accepted_mcqs_by_slot") or {}).items():
        if isinstance(v, dict):
            try:
                idx = int(k)
                if 0 <= idx < 18:
                    carried_mcqs_by_slot[idx] = dict(v)
            except (TypeError, ValueError):
                continue
    carried_gate_records: Dict[str, Dict[str, Any]] = {
        str(k): dict(v)
        for k, v in (carry.get("accepted_gate_records_by_slot") or {}).items()
        if isinstance(v, dict) and v.get("accepted") is True
    }
    # Drop any carried MCQ that lacks matching gate-accepted evidence.
    carried_mcqs_by_slot = {
        idx: q
        for idx, q in carried_mcqs_by_slot.items()
        if f"q_{idx + 1}" in carried_gate_records
    }
    carried_raw_coding = carry.get("raw_coding")
    has_carried_coding = isinstance(carried_raw_coding, list) and len(carried_raw_coding) >= 2
    if has_carried_coding:
        raw_coding = list(carried_raw_coding)
        if isinstance(carry.get("coding_meta"), dict):
            coding_meta.update(carry["coding_meta"])
    if carried_mcqs_by_slot and isinstance(carry.get("mcq_meta"), dict):
        mcq_meta.update(carry["mcq_meta"])

    if is_round2_llm_breaker_open():
        record_fallback(
            application_id,
            role_title,
            "full",
            "breaker_open",
            "Round 2 Gemini circuit breaker open; serving pre-audited static bank immediately",
        )
    else:
        need_mcqs = not carried_mcqs_by_slot
        need_coding = not has_carried_coding
        if need_mcqs or need_coding:
            with ThreadPoolExecutor(max_workers=2) as executor:
                mcq_future = (
                    _submit_with_deadline(
                        executor,
                        _generate_mcqs_call,
                        role_title,
                        role_description,
                        skills_required,
                        subtopics,
                        application_id,
                        unique_models,
                        api_key,
                        meta_out=mcq_meta,
                        variation_seed=variation_token,
                        prior_questions=prior_question_stems,
                    )
                    if need_mcqs
                    else None
                )
                coding_future = (
                    _submit_with_deadline(
                        executor,
                        _generate_coding_call,
                        role_title,
                        role_description,
                        skills_required,
                        subtopics,
                        application_id,
                        unique_models,
                        api_key,
                        meta_out=coding_meta,
                        variation_seed=variation_token,
                        prior_questions=prior_question_stems,
                    )
                    if need_coding
                    else None
                )
                if mcq_future is not None:
                    raw_mcqs = mcq_future.result()
                if coding_future is not None:
                    raw_coding = coding_future.result()

    # Models routinely return "Easy"/"Medium"/"Hard".  Normalize before any
    # tier filtering so a successful call is never silently discarded.
    raw_mcqs = _normalize_mcq_difficulties(raw_mcqs)

    raw_bank_mcqs = fallback_mcq_provider(None, role_title, candidate_seed=application_id)
    if isinstance(raw_bank_mcqs, tuple):
        bank_mcqs = list(raw_bank_mcqs[0] or [])
        default_bank_coding = list(raw_bank_mcqs[1] or []) if len(raw_bank_mcqs) > 1 else []
    else:
        bank_mcqs = list(raw_bank_mcqs or [])
        default_bank_coding = []

    # The tuple provider already returns the correct domain coding bank.  Use
    # it instead of re-calling the provider with a theme string (which used to
    # fall through to the Full Stack default bank).
    if default_bank_coding:
        bank_coding = list(default_bank_coding)
    elif fallback_coding_provider:
        raw_bank_coding = fallback_coding_provider(role_title)
        if isinstance(raw_bank_coding, tuple):
            bank_coding = list(raw_bank_coding[1]) if len(raw_bank_coding) > 1 else list(raw_bank_coding[0])
        elif isinstance(raw_bank_coding, list) and raw_bank_coding:
            bank_coding = raw_bank_coding
        else:
            bank_coding = []
    else:
        bank_coding = []

    # Bank problems predate the signature contract. Infer it from their
    # starter code so strict dispatch and the real C harness work for them too.
    bank_coding = [
        dict(problem, signature=infer_coding_signature(problem))
        for problem in bank_coding
    ]

    # 2. Process and Validate MCQs through the fail-closed content gate.
    gate_meta: Dict[str, Any] = {
        "version": "r2-qg-v1",
        "policy": "fail_closed",
        "review_model": "",
        "initial_rejections": 0,
        "revised_accepted": 0,
        "bank_fallback_count": 0,
        "final_rejections": [],
        "questions": [],
    }
    review_meta: Dict[str, Any] = {}
    review_models = list(
        getattr(settings, "gemini_review_model_list", None) or unique_models
    )

    candidates: List[Dict[str, Any]] = []
    requested_tiers: Dict[str, str] = {}
    if isinstance(raw_mcqs, list):
        for slot_index, raw_q in enumerate(raw_mcqs[:18]):
            if not isinstance(raw_q, dict):
                continue
            tier = _mcq_slot_tier(slot_index)
            candidate = dict(raw_q)
            # The prompt assigns slots positionally. Re-keying here prevents a
            # duplicated or skipped model ID from shifting a question into the
            # wrong difficulty tier.
            candidate["id"] = f"q_{slot_index + 1}"
            candidate["difficulty"] = tier
            candidate["points"] = 3 if tier == "easy" else 5
            candidates.append(candidate)
            requested_tiers[candidate["id"]] = tier
    if not carried_mcqs_by_slot and len(candidates) < 15:
        record_fallback(
            application_id,
            role_title,
            "mcq",
            "all",
            f"Insufficient raw MCQs returned ({len(candidates)}); "
            "remaining slots must pass the quality gate from the bank",
        )

    accepted_by_slot: Dict[int, Dict[str, Any]] = dict(carried_mcqs_by_slot)
    rejections: List[Dict[str, Any]] = []
    last_question_by_slot: Dict[str, str] = {}
    if carried_mcqs_by_slot:
        for idx in sorted(carried_mcqs_by_slot):
            slot_id = f"q_{idx + 1}"
            gate_meta["questions"].append(carried_gate_records[slot_id])
        for slot_index in range(18):
            requested_tiers[f"q_{slot_index + 1}"] = _mcq_slot_tier(slot_index)
        carried_rejections = carry.get("rejections") if isinstance(carry.get("rejections"), list) else []
        carried_rej_by_slot = {
            str(r.get("slot")): dict(r)
            for r in carried_rejections
            if isinstance(r, dict) and r.get("slot")
        }
        for slot_index in range(18):
            if slot_index in accepted_by_slot:
                continue
            slot_id = f"q_{slot_index + 1}"
            rejections.append(
                carried_rej_by_slot.get(slot_id)
                or {
                    "slot": slot_id,
                    "stage": "carryover_missing",
                    "issues": ["Slot did not pass quality gate on the previous attempt; generate a fresh compliant question."],
                }
            )
        if isinstance(carry.get("last_question_by_slot"), dict):
            last_question_by_slot.update(
                {str(k): str(v) for k, v in carry["last_question_by_slot"].items()}
            )
    if (candidates or (carried_mcqs_by_slot and rejections)) and not is_round2_llm_breaker_open() and time.monotonic() < budget_deadline:
        if candidates:
            with ThreadPoolExecutor(max_workers=2) as executor:
                blind_future = _submit_with_deadline(
                    executor,
                    _validate_mcqs_call,
                    candidates,
                    role_title,
                    application_id,
                    unique_models,
                    api_key,
                )
                review_future = _submit_with_deadline(
                    executor,
                    _review_mcqs_call,
                    candidates,
                    role_title,
                    role_description,
                    skills_required,
                    application_id,
                    review_models,
                    api_key,
                    review_meta,
                )
                blind_map = blind_future.result()
                review_map = review_future.result()
            accepted, rejections = _evaluate_mcq_gate(
                candidates,
                requested_tiers,
                blind_map,
                review_map,
                evidence_out=gate_meta["questions"],
                evidence_pass="initial",
            )
            initial_rejections = list(rejections)
            gate_meta["initial_rejections"] = len(rejections)
            gate_meta["review_model"] = review_meta.get("model_used") or ""

            for q in accepted:
                q_id = str(q.get("id") or "")
                if not q_id.startswith("q_"):
                    continue
                try:
                    accepted_by_slot[int(q_id.split("_")[-1]) - 1] = q
                except ValueError:
                    continue

        # Repair rejected slots up to round2_max_mcq_rewrites passes (default 5),
        # passing the previous rejected stem and concrete evidence guidance for hard slots,
        # and escalating to non-lite models on pass 2+ while honoring the budget.
        max_rewrites = max(1, int(getattr(settings, "round2_max_mcq_rewrites", 5) or 5))
        for q in candidates:
            q_id = str(q.get("id") or "")
            if q_id:
                last_question_by_slot[q_id] = str(q.get("question") or "")
        escalated_models = _escalated_rewrite_models(unique_models, review_models)
        empty_rewrite_retries = 0
        for rewrite_attempt in range(1, max_rewrites + 1):
            remaining_budget = budget_deadline - time.monotonic()
            min_required = 0.0 if rewrite_attempt == 1 else 20.0
            if (
                not rejections
                or is_round2_llm_breaker_open()
                or remaining_budget <= min_required
            ):
                break

            active_rejections = list(rejections)
            rewrite_specs: List[Dict[str, Any]] = []
            for rejection in active_rejections:
                slot_id = str(rejection.get("slot") or "")
                if not slot_id.startswith("q_"):
                    continue
                try:
                    slot_index = int(slot_id.split("_")[-1]) - 1
                except ValueError:
                    continue
                issues = rejection.get("issues") or []
                if rewrite_attempt == 1:
                    record_fallback(
                        application_id,
                        role_title,
                        "mcq",
                        slot_id,
                        "Content gate rejected: " + "; ".join(str(issue) for issue in issues),
                    )
                rewrite_specs.append(
                    {
                        "slot": slot_id,
                        "difficulty": requested_tiers.get(slot_id, "medium"),
                        "topic": _slot_subtopic(subtopics, slot_index),
                        "previous_question": last_question_by_slot.get(slot_id, ""),
                        "attempt_number": rewrite_attempt,
                        "issues": issues,
                    }
                )

            if not rewrite_specs:
                break

            rewrite_models_for_attempt = (
                unique_models if (rewrite_attempt == 1 and not carried_mcqs_by_slot) else escalated_models
            )
            rewritten_raw = _regenerate_mcq_slots_call(
                rewrite_specs,
                role_title,
                role_description,
                skills_required,
                rewrite_models_for_attempt,
                api_key,
                meta_out=review_meta,
            )
            rewritten_raw = _normalize_mcq_difficulties(rewritten_raw)
            rewritten_candidates: List[Dict[str, Any]] = []
            if isinstance(rewritten_raw, list):
                spec_by_slot = {
                    str(spec.get("slot")): spec for spec in rewrite_specs
                }
                seen_rewrite_ids: set[str] = set()
                for item in rewritten_raw:
                    if not isinstance(item, dict):
                        continue
                    slot_id = str(item.get("id") or "")
                    # Match the requested slot explicitly. The old positional
                    # fallback let a rewrite for q_5 be pasted into q_8, which
                    # consumed a slot with a question the model never wrote for
                    # it.
                    spec = spec_by_slot.get(slot_id)
                    if spec is None or slot_id in seen_rewrite_ids:
                        continue
                    seen_rewrite_ids.add(slot_id)
                    candidate = dict(item)
                    candidate["id"] = slot_id
                    candidate["difficulty"] = spec["difficulty"]
                    candidate["points"] = 3 if spec["difficulty"] == "easy" else 5
                    rewritten_candidates.append(candidate)
                    last_question_by_slot[slot_id] = str(candidate.get("question") or "")

            if is_round2_llm_breaker_open() or time.monotonic() >= budget_deadline:
                break
            if not rewritten_candidates:
                if (
                    rewritten_raw is None
                    and empty_rewrite_retries < 1
                    and (budget_deadline - time.monotonic()) > 30.0
                ):
                    empty_rewrite_retries += 1
                    logger.info(
                        "[ROUND2] Rewrite attempt %d returned None for %d slots; retrying once more with escalated models",
                        rewrite_attempt,
                        len(rewrite_specs),
                    )
                    continue
                break

            with ThreadPoolExecutor(max_workers=2) as executor:
                blind_future = _submit_with_deadline(
                    executor,
                    _validate_mcqs_call,
                    rewritten_candidates,
                    role_title,
                    application_id,
                    unique_models,
                    api_key,
                )
                review_future = _submit_with_deadline(
                    executor,
                    _review_mcqs_call,
                    rewritten_candidates,
                    role_title,
                    role_description,
                    skills_required,
                    application_id,
                    review_models,
                    api_key,
                    review_meta,
                )
                blind_retry = blind_future.result()
                review_retry = review_future.result()
            accepted_retry, retry_rejections = _evaluate_mcq_gate(
                rewritten_candidates,
                requested_tiers,
                blind_retry,
                review_retry,
                evidence_out=gate_meta["questions"],
                evidence_pass="rewrite" if rewrite_attempt == 1 else f"rewrite_{rewrite_attempt}",
            )
            evaluated_slots = {str(q.get("id") or "") for q in rewritten_candidates}
            rejections = retry_rejections + [
                rejection
                for rejection in active_rejections
                if str(rejection.get("slot")) not in evaluated_slots
            ]
            gate_meta["revised_accepted"] = int(gate_meta.get("revised_accepted") or 0) + len(accepted_retry)
            for q in accepted_retry:
                q_id = str(q.get("id") or "")
                try:
                    accepted_by_slot[int(q_id.split("_")[-1]) - 1] = q
                except ValueError:
                    continue

    # Fill every still-empty slot from the pre-audited static bank with ZERO
    # Gemini validation calls, drawing randomly on every run and avoiding
    # previously served stems first. A medium item is never relabelled as hard.
    bank_candidates: List[Dict[str, Any]] = []
    bank_requested_tiers: Dict[str, str] = {}
    used_bank: set[str] = set()
    used_bank_topics_easy: set[str] = set()
    prior_stems_lower = {
        _normalize_question_stem(stem)
        for stem in (prior_question_stems or [])
        if _normalize_question_stem(stem)
    }
    bank_rng = random.SystemRandom()

    for slot_index in range(18):
        if slot_index in accepted_by_slot:
            continue
        tier = _mcq_slot_tier(slot_index)
        bank_pool = [
            q
            for q in bank_mcqs
            if isinstance(q, dict)
            and _normalize_difficulty_label(q.get("difficulty")) == tier
            and str(q.get("id") or q.get("question") or "") not in used_bank
            and str(q.get("question") or "").strip().lower() not in used_bank
        ]
        if not bank_pool:
            continue
        bank_rng.shuffle(bank_pool)
        if prior_stems_lower:
            bank_pool.sort(
                key=lambda q: (
                    1
                    if _normalize_question_stem(q.get("question")) in prior_stems_lower
                    else 0
                )
            )
        if tier == "easy":
            distinct_topic_pool = [
                q
                for q in bank_pool
                if str(q.get("topic") or "").strip().lower() not in used_bank_topics_easy
            ]
            if distinct_topic_pool:
                bank_pool = distinct_topic_pool

        bank_q = bank_pool[0]
        bank_key = str(bank_q.get("id") or bank_q.get("question") or "")
        used_bank.add(bank_key)
        stem_key = str(bank_q.get("question") or "").strip().lower()
        if stem_key:
            used_bank_topics_easy.add(str(bank_q.get("topic") or "").strip().lower())
            used_bank.add(stem_key)
        slot_id = f"q_{slot_index + 1}"
        candidate = dict(bank_q)
        candidate["id"] = slot_id
        candidate["difficulty"] = tier
        candidate["points"] = 3 if tier == "easy" else 5
        candidate["_origin"] = "bank"
        bank_candidates.append(candidate)
        bank_requested_tiers[slot_id] = tier

    if bank_candidates:
        accepted_bank, bank_rejections = _evaluate_preaudited_bank_candidates(
            bank_candidates,
            bank_requested_tiers,
            evidence_out=gate_meta["questions"],
        )
        for q in accepted_bank:
            q_id = str(q.get("id") or "")
            try:
                accepted_by_slot[int(q_id.split("_")[-1]) - 1] = q
            except ValueError:
                continue
        gate_meta["bank_fallback_count"] = len(accepted_bank)
        rejections.extend(bank_rejections)

    gate_meta["final_rejections"] = [
        {
            "slot": rejection.get("slot"),
            "stage": rejection.get("stage"),
            "issues": [str(issue)[:300] for issue in (rejection.get("issues") or [])[:5]],
            "issue_type": rejection.get("issue_type"),
            "difficulty_vote": rejection.get("difficulty_vote"),
            "minimum_experience_years": rejection.get("minimum_experience_years"),
            "confidence": rejection.get("confidence"),
            "reason": str(rejection.get("reason") or "")[:500],
        }
        for rejection in rejections
    ]

    missing_slots = [index for index in range(18) if index not in accepted_by_slot]
    if missing_slots:
        missing_ids = ", ".join(f"q_{index + 1}" for index in missing_slots)
        message = (
            "Round 2 could not produce a fully approved assessment: "
            f"{18 - len(missing_slots)}/18 MCQ slots passed the quality gate; "
            f"missing {missing_ids}. No unapproved bank questions will be served. "
            "Retry generation."
        )
        gate_meta["missing_slots"] = [f"q_{index + 1}" for index in missing_slots]
        record_fallback(application_id, role_title, "mcq", "gate", message)
        accepted_evidence_map = {
            str(record.get("slot")): record
            for record in gate_meta["questions"]
            if isinstance(record, dict) and record.get("accepted") is True and record.get("slot")
        }
        partial_state = {
            "accepted_mcqs_by_slot": {
                idx: q
                for idx, q in accepted_by_slot.items()
                if f"q_{idx + 1}" in accepted_evidence_map
            },
            "accepted_gate_records_by_slot": {
                f"q_{idx + 1}": accepted_evidence_map[f"q_{idx + 1}"]
                for idx in accepted_by_slot
                if f"q_{idx + 1}" in accepted_evidence_map
            },
            "rejections": [
                r for r in rejections if isinstance(r, dict) and r.get("slot") in set(gate_meta["missing_slots"])
            ],
            "last_question_by_slot": dict(last_question_by_slot),
            "raw_coding": list(raw_coding) if isinstance(raw_coding, list) and len(raw_coding) >= 2 else None,
            "coding_meta": dict(coding_meta),
            "mcq_meta": dict(mcq_meta),
            "missing_slots": list(missing_slots),
        }
        raise AssessmentGenerationError(message, partial_state=partial_state)

    # Every served MCQ must trace to an accepted record from the same gate.
    accepted_evidence = {
        str(record.get("slot")): record
        for record in gate_meta["questions"]
        if record.get("accepted") is True
    }
    unapproved = [
        str(accepted_by_slot[index].get("id") or "?")
        for index in range(18)
        if str(accepted_by_slot[index].get("id") or "") not in accepted_evidence
    ]
    if unapproved:
        message = (
            "Round 2 produced questions without stored quality-gate evidence: "
            + ", ".join(unapproved)
            + ". Retry generation."
        )
        record_fallback(application_id, role_title, "mcq", "evidence", message)
        raise AssessmentGenerationError(message)

    final_by_slot = [
        dict(
            accepted_by_slot[index],
            _origin=accepted_by_slot[index].get("_origin") or "llm",
            _gate_slot=str(accepted_by_slot[index].get("id") or ""),
        )
        for index in range(18)
    ]

    # Reorder within tiers to avoid adjacent same-topic questions, while
    # carrying each question's accepted evidence record to its new id.
    ordered_mcqs = interleave_adjacent_topics(final_by_slot)
    for i, q in enumerate(ordered_mcqs, start=1):
        old_slot = str(q.pop("_gate_slot", "") or "")
        new_id = f"q_{i}"
        q["id"] = new_id
        q["points"] = 3 if _normalize_difficulty_label(q.get("difficulty")) == "easy" else 5
        evidence_record = accepted_evidence.get(old_slot)
        if evidence_record is not None:
            evidence_record["slot"] = new_id

    # 3. Process and Validate Coding Problems via code_runner
    final_coding_by_slot: Dict[int, Dict[str, Any]] = {}
    failures: List[Tuple[int, str]] = []
    valid_titles: List[str] = []
    prior_coding_stems = [
        str(stem)
        for stem in (prior_question_stems or [])
        if str(stem).lower().startswith("[coding")
    ] or list(prior_question_stems or [])

    raw_candidates = list(raw_coding[:2]) if isinstance(raw_coding, list) else []
    if len(raw_candidates) < 2:
        record_fallback(
            application_id,
            role_title,
            "coding",
            "all",
            "Insufficient coding problems returned; retrying before bank fallback",
        )
    else:
        for idx, candidate in enumerate(raw_candidates, start=1):
            slot_id = f"code_{idx}"
            p = dict(candidate)
            p["difficulty"] = "easy" if idx == 1 else "medium"
            p["points"] = 12 if idx == 1 else 18
            p["id"] = slot_id
            p["_origin"] = "llm"

            is_valid, reason, assembled = validate_coding_problem(p)
            if is_valid:
                final_coding_by_slot[idx] = dict(assembled, _origin="llm")
                valid_titles.append(str(assembled.get("title") or ""))
            else:
                record_fallback(
                    application_id,
                    role_title,
                    "coding",
                    slot_id,
                    f"Validation failed: {reason}",
                )
                failures.append((idx, reason))

    # A rejected problem is retried once with the validator's reason before the
    # static bank is used — unless Gemini itself failed to return problems (None)
    # or the circuit breaker / budget already closed the LLM path.
    if (
        raw_coding is not None
        and (failures or len(raw_candidates) < 2)
        and not is_round2_llm_breaker_open()
        and time.monotonic() < budget_deadline
    ):
        feedback_parts = [
            f"Slot code_{idx}: {reason}" for idx, reason in failures
        ]
        if len(raw_candidates) < 2:
            feedback_parts.append(
                "The previous response did not contain both coding challenges."
            )
        retry_meta: Dict[str, Any] = {}
        retry_raw = _generate_coding_call(
            role_title,
            role_description,
            skills_required,
            subtopics,
            application_id,
            unique_models,
            api_key,
            meta_out=retry_meta,
            variation_seed=f"{variation_token}-retry",
            prior_questions=prior_coding_stems
            + [title for title in valid_titles if title],
            retry_feedback="\n".join(feedback_parts),
        )
        if retry_meta.get("model_used"):
            coding_meta["model_used"] = retry_meta["model_used"]
        retry_list = retry_raw if isinstance(retry_raw, list) else []

        retry_slots = [idx for idx, _ in failures]
        if len(raw_candidates) < 2:
            retry_slots = [idx for idx in (1, 2) if idx not in final_coding_by_slot]

        for idx in retry_slots:
            slot_id = f"code_{idx}"
            retry_candidate = None
            for item in retry_list:
                if isinstance(item, dict) and str(item.get("id") or "") == slot_id:
                    retry_candidate = item
                    break
            if retry_candidate is None and idx - 1 < len(retry_list):
                if isinstance(retry_list[idx - 1], dict):
                    retry_candidate = retry_list[idx - 1]
            if retry_candidate is None:
                continue

            p = dict(retry_candidate)
            p["difficulty"] = "easy" if idx == 1 else "medium"
            p["points"] = 12 if idx == 1 else 18
            p["id"] = slot_id
            p["_origin"] = "llm"
            is_valid, retry_reason, assembled = validate_coding_problem(p)
            if is_valid:
                final_coding_by_slot[idx] = dict(assembled, _origin="llm")
            else:
                record_fallback(
                    application_id,
                    role_title,
                    "coding",
                    slot_id,
                    f"Retry validation failed: {retry_reason}",
                )

    final_coding: List[Dict[str, Any]] = []
    for idx in (1, 2):
        if idx in final_coding_by_slot:
            final_coding.append(final_coding_by_slot[idx])
        elif bank_coding:
            fb_code = (
                bank_coding[idx - 1]
                if idx - 1 < len(bank_coding)
                else bank_coding[0]
            )
            final_coding.append(dict(fb_code, _origin="bank"))

    # Ensure coding points and ids
    if len(final_coding) >= 2:
        final_coding[0]["id"] = "code_1"
        final_coding[0]["points"] = 12
        final_coding[0]["difficulty"] = "easy"
        final_coding[1]["id"] = "code_2"
        final_coding[1]["points"] = 18
        final_coding[1]["difficulty"] = "medium"

    # 4. Pure-Python Structure Validation. Any failure is retryable: swapping
    # in the raw bank here would serve ungated questions and silently relabel
    # 10 easy / 5 medium / 3 hard by position.
    is_struct_valid, struct_errors = validate_assessment_structure(ordered_mcqs, final_coding)
    if not is_struct_valid:
        message = (
            "Round 2 generated an assessment that failed structure validation: "
            + "; ".join(struct_errors[:5])
            + ". Retry generation."
        )
        record_fallback(
            application_id,
            role_title,
            "structure",
            "assessment_package",
            f"Structure validation failed: {'; '.join(struct_errors)}",
        )
        raise AssessmentGenerationError(message)

    # Count provenance before stripping the internal marker.
    llm_mcq_count = sum(1 for q in ordered_mcqs if q.get("_origin") != "bank")
    bank_mcq_count = len(ordered_mcqs) - llm_mcq_count
    llm_coding_count = sum(1 for c in final_coding if c.get("_origin") != "bank")
    bank_coding_count = len(final_coding) - llm_coding_count
    generation_source = _resolve_generation_source(
        llm_mcq_count, bank_mcq_count, llm_coding_count, bank_coding_count
    )

    # 5. Shuffle MCQ options in Python
    shuffled_mcqs = [shuffle_mcq_options(q, rng) for q in ordered_mcqs]
    for q in shuffled_mcqs:
        q.pop("_origin", None)
    for c in final_coding:
        c.pop("_origin", None)

    preaudited_bank_fallback = llm_mcq_count == 0 and bank_mcq_count == len(ordered_mcqs)
    model_used = (
        mcq_meta.get("model_used")
        or coding_meta.get("model_used")
        or ("preaudited_static_bank" if preaudited_bank_fallback else (unique_models[0] if unique_models else "gemini-flash-lite-latest"))
    )

    audit_meta = {
        "seed": seed_str,
        "prompt_version": ROUND2_PROMPT_VERSION,
        "model_used": model_used,
        "llm_mcq_count": llm_mcq_count,
        "bank_mcq_count": bank_mcq_count,
        "llm_coding_count": llm_coding_count,
        "bank_coding_count": bank_coding_count,
        "source": generation_source,
        "preaudited_bank_fallback": preaudited_bank_fallback,
        "breaker_open": is_round2_llm_breaker_open(),
        "fallback_records": get_fallback_records(application_id),
        "prior_question_count": len(prior_question_stems or []),
        "mcq_quality_gate": gate_meta,
    }

    return shuffled_mcqs, final_coding, audit_meta


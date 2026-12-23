import json
import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import uuid

logger = logging.getLogger(__name__)

# Set only by sandbox/Dockerfile. This is a defence-in-depth tripwire: even if a
# host process imports this module by mistake, it cannot compile or run code.
SANDBOX_CONTAINER_ENV = "HIRELENS_SANDBOX_CONTAINER"

TIMEOUT_SECONDS = 3.0
SUPPORTED_LANGUAGES = {
    "javascript", "js", "node",
    "python", "py", "python3",
    "java",
    "cpp", "c++",
    "c",
}


def _find_compiler(name: str, fallback_roots: list[str] | None = None) -> str | None:
    path = shutil.which(name)
    if path and "javapath" in path.lower():
        path = None
    if path and os.path.isfile(path):
        return path
    if fallback_roots:
        for root in fallback_roots:
            if os.path.isdir(root):
                for dirpath, _, files in os.walk(root):
                    for f in files:
                        target = f"{name}.exe" if os.name == "nt" else name
                        if f.lower() == target.lower():
                            cand = os.path.join(dirpath, f)
                            if os.path.isfile(cand):
                                return cand
    return shutil.which(name)


NODE_PATH = shutil.which("node") or "node"
PYTHON_PATH = shutil.which("python3") or shutil.which("python") or "python3"
GCC_PATH = shutil.which("gcc")
GPP_PATH = shutil.which("g++")
JAVAC_PATH = _find_compiler("javac", [r"C:\Program Files\Java", r"C:\Program Files (x86)\Java", "/usr/lib/jvm", "/usr/local/lib/jvm"])
JAVA_PATH = _find_compiler("java", [r"C:\Program Files\Java", r"C:\Program Files (x86)\Java", "/usr/lib/jvm", "/usr/local/lib/jvm"])


def _get_sandboxed_env() -> dict[str, str]:
    """Returns a minimal, isolated environment without sensitive API keys, DB secrets, or JWT secrets."""
    safe_keys = {
        "SYSTEMROOT", "PATH", "TEMP", "TMP", "PATHEXT", "COMSPEC", "WINDIR",
        "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS",
    }
    env = {k: os.environ[k] for k in safe_keys if k in os.environ}
    # Isolate Python from host user site-packages and force unbuffered,
    # UTF-8 output so harness JSON survives non-ASCII test data on Windows.
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _kill_process_tree(proc: subprocess.Popen) -> None:
    """Best-effort termination of a process and all children it spawned."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
        )
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _require_sandbox_container() -> None:
    if os.environ.get(SANDBOX_CONTAINER_ENV) != "1":
        raise RuntimeError(
            "Refusing to execute code outside the isolated sandbox container."
        )


def _compile_timeout(timeout: float) -> float:
    """Keeps compiler waits strictly below the host container timeout."""
    return min(10.0, max(4.0, timeout * 1.2))


def _run_process(
    cmd: list[str],
    cwd: str,
    timeout: float,
    stdin_data: str | None = None,
) -> tuple[int, str, str]:
    """Runs a command in a child process group so timeouts kill the whole tree."""
    _require_sandbox_container()
    popen_kwargs: dict = {
        "cwd": cwd,
        "stdin": subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "env": _get_sandboxed_env(),
        "close_fds": True,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **popen_kwargs)
    try:
        stdout, stderr = proc.communicate(input=stdin_data, timeout=timeout)
        return proc.returncode, stdout, stderr
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc)
        try:
            proc.communicate(timeout=2)
        except Exception:
            pass
        raise


def _run_single_case_processes(
    test_cases: list[dict],
    build_invocation,
    cwd: str,
    timeout: float,
    lang_label: str,
) -> list[dict]:
    """Executes each test case in its own child process with a private result file.

    Stdout is ignored completely so print/console.log/printf/exit(0) cannot forge
    a result or skip remaining test cases.
    """
    overall_budget = max(timeout + 2.0, min(22.0, timeout * 2.0))
    deadline = time.monotonic() + overall_budget
    collected: list[dict] = []

    for index, tc in enumerate(test_cases):
        tc_id = tc.get("id", index + 1)
        remaining = deadline - time.monotonic()
        if remaining <= 0.05:
            collected.extend(
                _failed_results(
                    test_cases[index:],
                    f"Time Limit Exceeded (>{int(timeout * 1000)}ms)",
                )
            )
            break

        result_path = os.path.join(cwd, f"hl_res_{index}_{uuid.uuid4().hex}.json")
        if os.path.exists(result_path):
            try:
                os.unlink(result_path)
            except Exception:
                pass

        try:
            cmd, stdin_data = build_invocation(index, tc, result_path)
            returncode, _stdout, stderr = _run_process(
                cmd,
                cwd=cwd,
                timeout=min(timeout, remaining),
                stdin_data=stdin_data,
            )
        except subprocess.TimeoutExpired:
            collected.extend(
                _failed_results(
                    test_cases[index:],
                    f"Time Limit Exceeded (>{int(timeout * 1000)}ms)",
                )
            )
            break
        except Exception as exc:
            collected.append(
                {
                    "id": tc_id,
                    "actual": None,
                    "error": str(exc)[:300],
                    "execution_time_ms": 0.0,
                }
            )
            continue
        finally:
            result_data = None
            read_err = None
            if os.path.isfile(result_path):
                try:
                    with open(result_path, "r", encoding="utf-8", errors="replace") as rf:
                        raw_text = rf.read().strip()
                    if raw_text:
                        parsed = json.loads(raw_text)
                        if isinstance(parsed, dict) and parsed.get("id") == tc_id:
                            result_data = parsed
                        else:
                            read_err = f"{lang_label} harness returned invalid result payload"
                except Exception as exc:
                    read_err = f"{lang_label} harness result parse error: {str(exc)[:120]}"
                try:
                    os.unlink(result_path)
                except Exception:
                    pass

        if returncode != 0:
            err_msg = stderr.strip() or f"{lang_label} runtime execution error (exit {returncode})"
            collected.append(
                {
                    "id": tc_id,
                    "actual": None,
                    "error": err_msg[:300],
                    "execution_time_ms": 0.0,
                }
            )
        elif result_data is None:
            collected.append(
                {
                    "id": tc_id,
                    "actual": None,
                    "error": read_err or f"{lang_label} exited early without returning a result",
                    "execution_time_ms": 0.0,
                }
            )
        else:
            collected.append(result_data)

    return collected


def _failed_results(test_cases: list[dict], error: str) -> list[dict]:
    return [
        {
            "id": tc.get("id"),
            "description": tc.get("description"),
            "input": tc.get("input"),
            "expected": _expected_value(tc),
            "actual": None,
            "error": error,
            "passed": False,
            "execution_time_ms": 0,
        }
        for tc in test_cases
    ]


_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _expected_value(test_case: dict) -> object:
    if "expected" in test_case:
        return test_case.get("expected")
    if "expected_output" in test_case:
        return test_case.get("expected_output")
    return test_case.get("output")


def _signature_parts(signature: dict | None) -> tuple[str, list[dict], str, bool]:
    """Normalizes the optional problem signature used for strict dispatch."""
    if not isinstance(signature, dict):
        return "", [], "", True
    fn_name = str(signature.get("function_name") or "").strip()
    if fn_name and not _IDENTIFIER_RE.match(fn_name):
        fn_name = ""
    params = [p for p in (signature.get("parameters") or []) if isinstance(p, dict)]
    ret_type = str(signature.get("return_type") or "").strip()
    order_matters = bool(signature.get("order_matters", True))
    return fn_name, params, ret_type, order_matters


def _canonical_equal(actual: object, expected: object, order_matters: bool = True) -> bool:
    """Compares a harness's JSON actual value with the stored expected value.

    The comparison lives here, in Python, so every language is judged by the
    same rules. Previously each harness embedded its own expected literal and
    compared there, which broke as soon as an expected string contained quotes
    (Java/C++ generated invalid source) and made ``list[str]`` behave
    differently per language.
    """
    if isinstance(expected, bool) or isinstance(actual, bool):
        return isinstance(actual, bool) and isinstance(expected, bool) and actual == expected
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        return (
            isinstance(actual, (int, float))
            and not isinstance(actual, bool)
            and actual == expected
        )
    if isinstance(expected, str):
        return isinstance(actual, str) and actual == expected
    if expected is None:
        return actual is None
    if isinstance(expected, (list, tuple)):
        if not isinstance(actual, (list, tuple)) or len(actual) != len(expected):
            return False
        if order_matters:
            return all(
                _canonical_equal(a, e, True) for a, e in zip(actual, expected)
            )
        remaining = list(actual)
        for expected_item in expected:
            for index, actual_item in enumerate(remaining):
                if _canonical_equal(actual_item, expected_item, True):
                    remaining.pop(index)
                    break
            else:
                return False
        return True
    return actual == expected


def _finalize_results(
    raw_results: list[dict] | None,
    test_cases: list[dict],
    order_matters: bool = True,
) -> list[dict]:
    """Attaches stored expectations and applies the canonical comparison."""
    raw_list = [r for r in (raw_results or []) if isinstance(r, dict)]
    by_id: dict[str, dict] = {}
    for result in raw_list:
        if result.get("id") is not None:
            by_id[str(result.get("id"))] = result

    finalized: list[dict] = []
    for index, test_case in enumerate(test_cases):
        case_id = test_case.get("id", index + 1)
        raw = by_id.get(str(case_id))
        if raw is None and index < len(raw_list):
            raw = raw_list[index]
        if raw is None:
            raw = {"actual": None, "error": "No result returned by the runner"}
        expected = _expected_value(test_case)
        actual = raw.get("actual")
        error = raw.get("error")
        if isinstance(error, str):
            error = error.strip() or None
        passed = error is None and _canonical_equal(actual, expected, order_matters)
        finalized.append(
            {
                "id": case_id,
                "description": test_case.get("description"),
                "input": test_case.get("input"),
                "expected": expected,
                "actual": actual,
                "error": error,
                "passed": passed,
                "execution_time_ms": raw.get("execution_time_ms", 0),
            }
        )
    return finalized


def _test_payload(test_cases: list[dict]) -> list[dict]:
    """Test cases safe to embed in a harness (never embeds expected values)."""
    return [
        {
            "id": tc.get("id", index + 1),
            "description": tc.get("description"),
            "input": tc.get("input"),
        }
        for index, tc in enumerate(test_cases)
    ]


def _json_string_literal(value: str) -> str:
    """A quoted JSON string safe to embed as a C/Java string literal."""
    return json.dumps(value, ensure_ascii=True)


_JS_RUNNER = """const fs = require('fs');
const vm = require('vm');

const __hl_cfg = JSON.parse(fs.readFileSync(0, 'utf8'));
const __hl_userSrc = fs.readFileSync(__hl_cfg.solution_path, 'utf8');
const __hl_tc = __hl_cfg.case;
const __hl_paramCount = __hl_cfg.param_count;
const __hl_missingMessage = __hl_cfg.missing_message;

const __hl_fn = vm.runInThisContext(
    __hl_userSrc + '\\n;(() => {\\n' + __hl_cfg.discovery + '\\nreturn __hl_fn;\\n})()',
    { filename: 'solution.js' }
);

const __hl_start = Date.now();
let __hl_actual = null;
let __hl_error = null;
try {
    if (typeof __hl_fn !== 'function') {
        throw new Error(__hl_missingMessage);
    }
    const __hl_rawInput = __hl_tc.input;
    if (__hl_paramCount > 0) {
        if (!Array.isArray(__hl_rawInput)) {
            throw new Error('Test case input must be a list of arguments');
        }
        __hl_actual = __hl_fn(...__hl_rawInput);
    } else if (Array.isArray(__hl_rawInput)) {
        try {
            __hl_actual = __hl_fn(...__hl_rawInput);
        } catch (__hl_err1) {
            __hl_actual = __hl_fn(__hl_rawInput);
        }
    } else if (typeof __hl_rawInput === 'object' && __hl_rawInput !== null) {
        try {
            __hl_actual = __hl_fn(...Object.values(__hl_rawInput));
        } catch (__hl_err2) {
            __hl_actual = __hl_fn(__hl_rawInput);
        }
    } else {
        __hl_actual = __hl_fn(__hl_rawInput);
    }
    if (__hl_actual === undefined) {
        __hl_actual = null;
    }
    JSON.stringify(__hl_actual);
} catch (__hl_err) {
    __hl_error = (__hl_err && __hl_err.message) ? __hl_err.message : String(__hl_err);
    __hl_actual = null;
}

fs.writeFileSync(
    __hl_cfg.result_path,
    JSON.stringify({
        id: __hl_tc.id,
        actual: __hl_actual,
        error: __hl_error,
        execution_time_ms: Date.now() - __hl_start,
    }),
    'utf8'
);
"""

_JS_LEGACY_DISCOVERY = """
let __hl_fn = typeof solution === 'function' ? solution : null;
if (!__hl_fn) {
    const __hl_candidateKeys = Object.keys(globalThis).filter(
        (key) =>
            typeof globalThis[key] === 'function' &&
            !['setTimeout', 'setInterval', 'setImmediate', 'clearTimeout', 'clearInterval', 'clearImmediate'].includes(key)
    );
    if (__hl_candidateKeys.length > 0) {
        __hl_fn = globalThis[__hl_candidateKeys[__hl_candidateKeys.length - 1]];
    }
}
"""


def _run_node_tests(
    user_code: str,
    test_cases: list[dict],
    signature: dict | None = None,
    timeout: float = TIMEOUT_SECONDS,
) -> list[dict]:
    fn_name, params, _, _ = _signature_parts(signature)
    if fn_name:
        discovery = (
            f"let __hl_fn = null;\n"
            f"try {{ __hl_fn = typeof {fn_name} === 'function' ? {fn_name} : null; }} "
            f"catch (__hl_lookupError) {{ __hl_fn = null; }}\n"
        )
        missing_message = f"function {fn_name}(...) is not defined"
    else:
        discovery = _JS_LEGACY_DISCOVERY
        missing_message = "function solution(...) is not defined"

    temp_dir = tempfile.mkdtemp()
    try:
        solution_path = os.path.join(temp_dir, "solution.js")
        runner_path = os.path.join(temp_dir, "runner.js")
        with open(solution_path, "w", encoding="utf-8") as f:
            f.write(user_code or "")
        with open(runner_path, "w", encoding="utf-8") as f:
            f.write(_JS_RUNNER)

        syntax_proc = subprocess.run(
            [NODE_PATH, "--check", solution_path],
            cwd=temp_dir,
            capture_output=True,
            text=True,
            timeout=_compile_timeout(timeout),
        )
        if syntax_proc.returncode != 0:
            err_msg = syntax_proc.stderr.strip() or "JavaScript syntax error"
            return _failed_results(test_cases, err_msg[:300])

        safe_cases = _test_payload(test_cases)

        def _build(idx: int, tc: dict, result_path: str) -> tuple[list[str], str]:
            cfg = {
                "solution_path": solution_path,
                "result_path": result_path,
                "case": safe_cases[idx],
                "param_count": len(params),
                "missing_message": missing_message,
                "discovery": discovery,
            }
            return [NODE_PATH, runner_path], json.dumps(cfg)

        return _run_single_case_processes(
            safe_cases, _build, temp_dir, timeout, "Node"
        )
    except subprocess.TimeoutExpired:
        return _failed_results(
            test_cases, f"Time Limit Exceeded (>{int(timeout * 1000)}ms)"
        )
    except Exception as exc:
        return _failed_results(test_cases, str(exc))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


_PYTHON_RUNNER = '''import inspect
import io
import json
import sys
import time

__hl_cfg = json.loads(sys.stdin.read())
sys.stdin = io.StringIO("")

with open(__hl_cfg["solution_path"], "r", encoding="utf-8", errors="replace") as __hl_sf:
    __hl_src = __hl_sf.read()

__hl_ns = {"__name__": "__candidate__"}
exec(compile(__hl_src, "solution.py", "exec"), __hl_ns)

__hl_tc = __hl_cfg["case"]
__hl_fn_name = __hl_cfg["fn_name"]
__hl_param_count = __hl_cfg["param_count"]
__hl_missing_message = __hl_cfg["missing_message"]

if __hl_fn_name:
    __hl_fn = __hl_ns.get(__hl_fn_name)
    if not callable(__hl_fn):
        __hl_sol_cls = __hl_ns.get("Solution")
        __hl_fn = None
        if isinstance(__hl_sol_cls, type):
            try:
                __hl_fn = getattr(__hl_sol_cls(), __hl_fn_name, None)
            except Exception:
                __hl_fn = None
else:
    __hl_fn = __hl_ns.get("solution")
    if __hl_fn is None:
        __hl_sol_cls = __hl_ns.get("Solution")
        if isinstance(__hl_sol_cls, type):
            try:
                __hl_inst = __hl_sol_cls()
                for __hl_meth in ("solution", "solve", "run"):
                    if callable(getattr(__hl_inst, __hl_meth, None)):
                        __hl_fn = getattr(__hl_inst, __hl_meth)
                        break
                if __hl_fn is None:
                    __hl_methods = [
                        getattr(__hl_inst, __hl_name)
                        for __hl_name in dir(__hl_inst)
                        if callable(getattr(__hl_inst, __hl_name))
                        and not __hl_name.startswith("_")
                    ]
                    __hl_fn = __hl_methods[0] if __hl_methods else None
            except Exception:
                __hl_fn = None
    if __hl_fn is None:
        __hl_candidates = [
            value
            for key, value in list(__hl_ns.items())
            if callable(value) and not key.startswith("_")
        ]
        if __hl_candidates:
            __hl_candidate = __hl_candidates[-1]
            if isinstance(__hl_candidate, type):
                try:
                    __hl_inst = __hl_candidate()
                    __hl_methods = [
                        getattr(__hl_inst, __hl_name)
                        for __hl_name in dir(__hl_inst)
                        if callable(getattr(__hl_inst, __hl_name))
                        and not __hl_name.startswith("_")
                    ]
                    __hl_fn = __hl_methods[0] if __hl_methods else __hl_candidate
                except Exception:
                    __hl_fn = __hl_candidate
            else:
                __hl_fn = __hl_candidate

__hl_start = time.perf_counter()
__hl_actual = None
__hl_error = None
try:
    if not callable(__hl_fn):
        raise NameError(__hl_missing_message)
    __hl_raw = __hl_tc.get("input")
    if __hl_param_count > 0:
        if isinstance(__hl_raw, dict):
            __hl_actual = __hl_fn(**__hl_raw)
        elif isinstance(__hl_raw, (list, tuple)):
            __hl_actual = __hl_fn(*__hl_raw)
        else:
            __hl_actual = __hl_fn(__hl_raw)
    else:
        __hl_sig = None
        try:
            __hl_sig = inspect.signature(__hl_fn)
        except (TypeError, ValueError):
            __hl_sig = None
        if isinstance(__hl_raw, dict):
            if __hl_sig is not None:
                try:
                    __hl_sig.bind(**__hl_raw)
                except TypeError:
                    try:
                        __hl_sig.bind(*__hl_raw.values())
                    except TypeError:
                        __hl_actual = __hl_fn(__hl_raw)
                    else:
                        __hl_actual = __hl_fn(*__hl_raw.values())
                else:
                    __hl_actual = __hl_fn(**__hl_raw)
            else:
                __hl_actual = __hl_fn(**__hl_raw)
        elif isinstance(__hl_raw, (list, tuple)):
            __hl_call_args = tuple(__hl_raw)
            if __hl_sig is not None:
                try:
                    __hl_sig.bind(*__hl_call_args)
                except TypeError:
                    try:
                        __hl_sig.bind(__hl_raw)
                    except TypeError:
                        pass
                    else:
                        __hl_call_args = (__hl_raw,)
            __hl_actual = __hl_fn(*__hl_call_args)
        else:
            __hl_actual = __hl_fn(__hl_raw)
    json.dumps(__hl_actual)
except SystemExit:
    sys.exit(0)
except Exception as __hl_err:
    __hl_error = "%s: %s" % (type(__hl_err).__name__, __hl_err)
    __hl_actual = None

__hl_duration_ms = round((time.perf_counter() - __hl_start) * 1000, 2)
with open(__hl_cfg["result_path"], "w", encoding="utf-8") as __hl_rf:
    json.dump(
        {
            "id": __hl_tc.get("id"),
            "actual": __hl_actual,
            "error": __hl_error,
            "execution_time_ms": __hl_duration_ms,
        },
        __hl_rf,
    )
'''


def _run_python_tests(
    user_code: str,
    test_cases: list[dict],
    signature: dict | None = None,
    timeout: float = TIMEOUT_SECONDS,
) -> list[dict]:
    fn_name, params, _, _ = _signature_parts(signature)
    if fn_name:
        missing_message = f"function {fn_name}(...) is not defined"
    else:
        missing_message = (
            "No callable solution function found. Please define 'def solution(...)'"
        )

    clean_code = (user_code or "").replace("\t", "    ")
    try:
        compile(clean_code, "solution.py", "exec")
    except SyntaxError as exc:
        return _failed_results(test_cases, f"SyntaxError: {exc}"[:300])

    temp_dir = tempfile.mkdtemp()
    try:
        solution_path = os.path.join(temp_dir, "solution.py")
        runner_path = os.path.join(temp_dir, "runner.py")
        with open(solution_path, "w", encoding="utf-8") as f:
            f.write(clean_code)
        with open(runner_path, "w", encoding="utf-8") as f:
            f.write(_PYTHON_RUNNER)

        safe_cases = _test_payload(test_cases)

        def _build(idx: int, tc: dict, result_path: str) -> tuple[list[str], str]:
            cfg = {
                "solution_path": solution_path,
                "result_path": result_path,
                "case": safe_cases[idx],
                "fn_name": fn_name,
                "param_count": len(params),
                "missing_message": missing_message,
            }
            return [PYTHON_PATH, runner_path], json.dumps(cfg)

        return _run_single_case_processes(
            safe_cases, _build, temp_dir, timeout, "Python"
        )
    except Exception as exc:
        return _failed_results(test_cases, str(exc))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _java_quote(value: str) -> str:
    pieces = ['"']
    for char in str(value):
        if char == "\\":
            pieces.append("\\\\")
        elif char == '"':
            pieces.append('\\"')
        elif char == "\n":
            pieces.append("\\n")
        elif char == "\r":
            pieces.append("\\r")
        elif char == "\t":
            pieces.append("\\t")
        elif char == "\b":
            pieces.append("\\b")
        elif char == "\f":
            pieces.append("\\f")
        elif ord(char) < 0x20:
            pieces.append(f"\\u{ord(char):04x}")
        else:
            pieces.append(char)
    pieces.append('"')
    return "".join(pieces)


def _py_to_java_expr(val, declared: str = "") -> str:
    declared_norm = (declared or "").strip().lower().replace(" ", "")
    if declared_norm in {"list[int]", "int[]", "array[int]"}:
        return "new int[]{" + ", ".join(str(int(x)) for x in (val or [])) + "}"
    if declared_norm in {"list[str]", "string[]", "array[str]"}:
        return "new String[]{" + ", ".join(_java_quote(x) for x in (val or [])) + "}"
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, str):
        return _java_quote(val)
    if isinstance(val, (list, tuple)):
        if not val:
            return "new Object[]{}"
        if all(isinstance(x, bool) for x in val):
            return "new boolean[]{" + ", ".join("true" if x else "false" for x in val) + "}"
        if all(isinstance(x, int) for x in val):
            return "new int[]{" + ", ".join(str(x) for x in val) + "}"
        if all(isinstance(x, (int, float)) for x in val):
            return "new double[]{" + ", ".join(str(x) for x in val) + "}"
        if all(isinstance(x, str) for x in val):
            return "new String[]{" + ", ".join(_java_quote(x) for x in val) + "}"
        if all(isinstance(x, (list, tuple)) and all(isinstance(y, int) for y in x) for x in val):
            rows = ["new int[]{" + ", ".join(str(y) for y in row) + "}" for row in val]
            return "new int[][]{" + ", ".join(rows) + "}"
        return "new Object[]{" + ", ".join(_py_to_java_expr(x) for x in val) + "}"
    if isinstance(val, dict):
        return "new HashMap<>()"
    return _java_quote(val)


def _cpp_quote(value: str) -> str:
    pieces = ['"']
    for char in str(value):
        if char == "\\":
            pieces.append("\\\\")
        elif char == '"':
            pieces.append('\\"')
        elif char == "\n":
            pieces.append("\\n")
        elif char == "\r":
            pieces.append("\\r")
        elif char == "\t":
            pieces.append("\\t")
        elif char == "\b":
            pieces.append("\\b")
        elif char == "\f":
            pieces.append("\\f")
        elif ord(char) < 0x20:
            pieces.append(f"\\{ord(char):03o}")
        else:
            pieces.append(char)
    pieces.append('"')
    return "".join(pieces)


def _py_to_cpp_expr(val, declared: str = "") -> str:
    declared_norm = (declared or "").strip().lower().replace(" ", "")
    if declared_norm in {"list[int]", "int[]", "array[int]"}:
        return "vector<int>{" + ", ".join(str(int(x)) for x in (val or [])) + "}"
    if declared_norm in {"list[str]", "string[]", "array[str]"}:
        return "vector<string>{" + ", ".join(_cpp_quote(x) for x in (val or [])) + "}"
    if val is None:
        return "{}"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, str):
        return _cpp_quote(val)
    if isinstance(val, (list, tuple)):
        if not val:
            return "{}"
        if all(isinstance(x, bool) for x in val):
            return "vector<bool>{" + ", ".join("true" if x else "false" for x in val) + "}"
        if all(isinstance(x, int) for x in val):
            return "vector<int>{" + ", ".join(str(x) for x in val) + "}"
        if all(isinstance(x, (int, float)) for x in val):
            return "vector<double>{" + ", ".join(str(x) for x in val) + "}"
        if all(isinstance(x, str) for x in val):
            return "vector<string>{" + ", ".join(_cpp_quote(x) for x in val) + "}"
        if all(isinstance(x, (list, tuple)) and all(isinstance(y, int) for y in x) for x in val):
            rows = ["vector<int>{" + ", ".join(str(y) for y in row) + "}" for row in val]
            return "vector<vector<int>>{" + ", ".join(rows) + "}"
        return "{" + ", ".join(_py_to_cpp_expr(x) for x in val) + "}"
    return _cpp_quote(val)


def _run_cpp_tests(
    user_code: str,
    test_cases: list[dict],
    signature: dict | None = None,
    timeout: float = TIMEOUT_SECONDS,
) -> list[dict]:
    compiler = GPP_PATH or GCC_PATH
    if not compiler:
        return _failed_results(
            test_cases,
            "C++ compiler (g++) is not available on this server.",
        )

    fn_name, params, _, _ = _signature_parts(signature)
    params = _effective_case_params(params, test_cases)
    call_name = fn_name or "solution"
    param_count = len(params)

    case_blocks = []
    for index, tc in enumerate(test_cases):
        tc_id = tc.get("id", index + 1)
        raw_inp = tc.get("input")
        if isinstance(raw_inp, (list, tuple)):
            args_exprs = [
                _py_to_cpp_expr(value, (params[i].get("type") if i < len(params) else ""))
                for i, value in enumerate(raw_inp)
            ]
        elif isinstance(raw_inp, dict):
            args_exprs = [
                _py_to_cpp_expr(value, (params[i].get("type") if i < len(params) else ""))
                for i, value in enumerate(raw_inp.values())
            ]
        else:
            args_exprs = [_py_to_cpp_expr(raw_inp, params[0].get("type") if params else "")]

        arg_decls = [
            f"auto __hl_arg{i} = {expr};" for i, expr in enumerate(args_exprs)
        ]
        arg_decls_str = "\n            ".join(arg_decls)
        arg_vars_str = ", ".join(
            f"__hl_arg{i}" for i in range(len(args_exprs))
        )

        block = f"""
        case {index}: {{
            {arg_decls_str}
            auto __hl_t0 = std::chrono::high_resolution_clock::now();
            std::string __hl_actual = "null";
            std::string __hl_error = "null";
            try {{
                auto __hl_value = __hl_invoke(sol, {arg_vars_str});
                std::ostringstream __hl_out;
                printVal(__hl_out, __hl_value);
                __hl_actual = __hl_out.str();
            }} catch (const std::exception& __hl_exc) {{
                __hl_error = jsonQuote(std::string("Error: ") + __hl_exc.what());
            }} catch (...) {{
                __hl_error = jsonQuote("Unknown runtime exception");
            }}
            auto __hl_t1 = std::chrono::high_resolution_clock::now();
            double __hl_ms = std::chrono::duration<double, std::milli>(__hl_t1 - __hl_t0).count();
            std::ofstream __hl_rf(__hl_result_path, std::ios::binary | std::ios::trunc);
            if (!__hl_rf) return 2;
            __hl_rf << "{{\\"id\\": {tc_id}, \\"actual\\": " << __hl_actual
                    << ", \\"execution_time_ms\\": " << __hl_ms
                    << ", \\"error\\": " << __hl_error << "}}";
            __hl_rf.flush();
            break;
        }}"""
        case_blocks.append(block)

    cases_code = "\n".join(case_blocks)

    harness_code = f"""#include <iostream>
#include <fstream>
#include <sstream>
#include <cstdio>
#include <vector>
#include <string>
#include <chrono>
#include <algorithm>
#include <cmath>
#include <set>
#include <map>
#include <unordered_map>
#include <unordered_set>
#include <queue>
#include <stack>
#include <deque>
#include <numeric>
#include <climits>
#include <cstring>
#include <cstdlib>
#include <cstdint>

using namespace std;

{user_code}

#ifdef main
#undef main
#endif

inline std::string jsonQuote(const std::string& s) {{
    std::ostringstream out;
    out << '"';
    for (unsigned char c : s) {{
        switch (c) {{
            case '"': out << "\\\\\\""; break;
            case '\\\\': out << "\\\\\\\\"; break;
            case '\\n': out << "\\\\n"; break;
            case '\\r': out << "\\\\r"; break;
            case '\\t': out << "\\\\t"; break;
            case '\\b': out << "\\\\b"; break;
            case '\\f': out << "\\\\f"; break;
            default:
                if (c < 0x20) {{
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\\\u%04x", c);
                    out << buf;
                }} else {{
                    out << c;
                }}
        }}
    }}
    out << '"';
    return out.str();
}}

template<typename T>
void printVal(std::ostream& out, const T& val) {{ out << val; }}

inline void printVal(std::ostream& out, bool b) {{ out << (b ? "true" : "false"); }}

inline void printVal(std::ostream& out, const std::string& s) {{ out << jsonQuote(s); }}
inline void printVal(std::ostream& out, const char* s) {{
    if (s == nullptr) out << "null"; else out << jsonQuote(std::string(s));
}}
inline void printVal(std::ostream& out, char* s) {{
    if (s == nullptr) out << "null"; else out << jsonQuote(std::string(s));
}}

template<typename T>
void printVal(std::ostream& out, const std::vector<T>& vec) {{
    out << "[";
    for (size_t i = 0; i < vec.size(); ++i) {{
        if (i > 0) out << ", ";
        printVal(out, vec[i]);
    }}
    out << "]";
}}

template<typename S, typename... Args>
auto __hl_call_member(int, S& sol, Args&&... args) -> decltype(sol.{call_name}(std::forward<Args>(args)...)) {{
    return sol.{call_name}(std::forward<Args>(args)...);
}}

template<typename S, typename... Args>
auto __hl_call_free(long, S&, Args&&... args) -> decltype({call_name}(std::forward<Args>(args)...)) {{
    return {call_name}(std::forward<Args>(args)...);
}}

template<typename S, typename... Args>
auto __hl_invoke(S& sol, Args&&... args) -> decltype(__hl_call_member(0, sol, std::forward<Args>(args)...)) {{
    return __hl_call_member(0, sol, std::forward<Args>(args)...);
}}

int main(int argc, char** argv) {{
    if (argc < 2) return 2;
    std::string __hl_result_path;
    if (!std::getline(std::cin, __hl_result_path) || __hl_result_path.empty()) return 2;
    std::fclose(stdin);
    int __hl_case_idx = std::atoi(argv[1]);
    struct DummySolution {{}};
#ifdef HAS_CLASS_SOLUTION
    Solution sol;
#else
    DummySolution sol;
#endif
    switch (__hl_case_idx) {{
{cases_code}
        default: return 2;
    }}
    return 0;
}}
"""
    if "class Solution" in (user_code or "") or "struct Solution" in (user_code or ""):
        harness_code = "#define HAS_CLASS_SOLUTION 1\n" + harness_code

    temp_dir = tempfile.mkdtemp()
    try:
        cpp_path = os.path.join(temp_dir, "harness.cpp")
        exe_path = os.path.join(temp_dir, "harness.exe" if os.name == "nt" else "harness")
        with open(cpp_path, "w", encoding="utf-8") as f:
            f.write(harness_code)

        comp_proc = subprocess.run(
            [compiler, "-std=c++17", "-O2", cpp_path, "-o", exe_path],
            cwd=temp_dir,
            capture_output=True,
            text=True,
            timeout=_compile_timeout(timeout),
        )
        if comp_proc.returncode != 0:
            err_msg = comp_proc.stderr.strip() or "C++ compilation error"
            return _failed_results(test_cases, err_msg[:300])

        safe_cases = _test_payload(test_cases)
        return _run_single_case_processes(
            safe_cases,
            lambda idx, _tc, result_path: ([exe_path, str(idx)], f"{result_path}\n"),
            temp_dir,
            timeout,
            "C++",
        )
    except subprocess.TimeoutExpired:
        return _failed_results(
            test_cases, f"Time Limit Exceeded (>{int(timeout * 1000)}ms)"
        )
    except Exception as exc:
        return _failed_results(test_cases, str(exc))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _c_type_kind(declared: str) -> str | None:
    normalized = (declared or "").strip().lower().replace(" ", "")
    if normalized in {"int", "integer", "long"}:
        return "int"
    if normalized in {"bool", "boolean"}:
        return "bool"
    if normalized in {"str", "string"}:
        return "str"
    if normalized in {"list[int]", "int[]", "array[int]"}:
        return "int_list"
    if normalized in {"list[str]", "string[]", "array[str]"}:
        return "str_list"
    return None


def _c_string_literal(value: str) -> str:
    """Emits a C string literal using octal escapes for non-ASCII bytes."""
    pieces = ['"']
    for byte in str(value).encode("utf-8"):
        if byte == 0x22:
            pieces.append('\\"')
        elif byte == 0x5C:
            pieces.append("\\\\")
        elif 0x20 <= byte < 0x7F:
            pieces.append(chr(byte))
        else:
            pieces.append(f"\\{byte:03o}")
    pieces.append('"')
    return "".join(pieces)


def _c_arg_declarations(kind: str, value, name: str) -> tuple[list[str], str]:
    """Returns declarations plus the expression passed to the candidate."""
    if kind == "int":
        return [f"int {name} = {int(value)};"], name
    if kind == "bool":
        return [f"bool {name} = {'true' if value else 'false'};"], name
    if kind == "str":
        return [f"const char* {name} = {_c_string_literal(value)};"], name
    if kind == "int_list":
        items = ", ".join(str(int(item)) for item in value or [])
        return (
            [
                f"int {name}_data[] = {{{items}}};",
                f"int {name}_size = {len(value or [])};",
            ],
            f"{name}_data, {name}_size",
        )
    if kind == "str_list":
        items = ", ".join(
            f"(char*){_c_string_literal(item)}" for item in value or []
        )
        return (
            [
                f"char* {name}_data[] = {{{items}}};",
                f"int {name}_size = {len(value or [])};",
            ],
            f"{name}_data, {name}_size",
        )
    raise ValueError(f"Unsupported C parameter type: {kind}")


def _run_c_tests(
    user_code: str,
    test_cases: list[dict],
    signature: dict | None = None,
    timeout: float = TIMEOUT_SECONDS,
) -> list[dict]:
    """Real C11 harness for the five-type Round 2 contract.

    The old runner compiled C as C++ and used a scalar-only shim, so every
    array or string problem failed with a C++ overload error. This harness
    compiles the candidate's file with gcc and follows the starter's
    ``T* arr, int arrSize`` / ``T* fn(..., int* returnSize)`` conventions.
    """
    compiler = GCC_PATH
    if not compiler:
        return _failed_results(
            test_cases, "C compiler (gcc) is not available on this server."
        )

    fn_name, params, ret_type, _ = _signature_parts(signature)
    call_name = fn_name or "solution"
    param_kinds = [_c_type_kind(str(p.get("type") or "int")) for p in params]
    if any(kind is None for kind in param_kinds):
        return _failed_results(
            test_cases,
            "C harness cannot run this signature: supported types are int, str, bool, list[int], list[str].",
        )
    ret_kind = _c_type_kind(ret_type) if ret_type else None
    if ret_type and ret_kind is None:
        return _failed_results(
            test_cases,
            f"C harness cannot run this return type: {ret_type}.",
        )
    if not ret_type:
        # Legacy bank problems: infer the return shape from the first concrete
        # expected value so an old package still runs in the real C harness.
        saw_list = False
        for tc in test_cases:
            expected = _expected_value(tc)
            if isinstance(expected, (list, tuple)):
                saw_list = True
            inferred = _c_type_kind(_value_type_name(expected))
            if inferred:
                ret_kind = inferred
                break
        if ret_kind is None and saw_list:
            ret_kind = "int_list"
    ret_kind = ret_kind or "int"

    if not param_kinds and test_cases:
        # Legacy bank problem without a signature: infer each argument from
        # the first concrete value seen at that position across all cases.
        widest = 0
        for tc in test_cases:
            raw_inp = tc.get("input")
            if isinstance(raw_inp, (list, tuple)):
                widest = max(widest, len(raw_inp))
            elif isinstance(raw_inp, dict):
                widest = max(widest, len(raw_inp))
            elif raw_inp is not None:
                widest = max(widest, 1)
        for arg_index in range(widest):
            kind = None
            for tc in test_cases:
                raw_inp = tc.get("input")
                if isinstance(raw_inp, (list, tuple)):
                    args = list(raw_inp)
                elif isinstance(raw_inp, dict):
                    args = list(raw_inp.values())
                else:
                    args = [raw_inp]
                if arg_index < len(args):
                    kind = _c_type_kind(_value_type_name(args[arg_index]))
                    if kind:
                        break
            param_kinds.append(kind or "int_list")

    case_blocks = []
    for index, tc in enumerate(test_cases):
        tc_id = tc.get("id", index + 1)
        raw_inp = tc.get("input")
        if isinstance(raw_inp, (list, tuple)):
            args = list(raw_inp)
        elif isinstance(raw_inp, dict):
            args = list(raw_inp.values())
        else:
            args = [raw_inp]
        if len(args) != len(param_kinds):
            return _failed_results(
                test_cases,
                f"C harness argument mismatch on case #{tc_id}: expected {len(param_kinds)} arguments, got {len(args)}.",
            )

        declarations: list[str] = []
        call_args: list[str] = []
        for arg_index, (kind, value) in enumerate(zip(param_kinds, args)):
            decls, expr = _c_arg_declarations(kind, value, f"__hl_arg{arg_index}")
            declarations.extend(decls)
            call_args.append(expr)

        decl_block = "\n            ".join(declarations)
        args_block = ", ".join(call_args)
        return_size_decl = "int __hl_returnSize = 0;" if ret_kind in {"int_list", "str_list"} else ""
        if ret_kind in {"int_list", "str_list"}:
            call_expr = f"{call_name}({args_block}, &__hl_returnSize)" if args_block else f"{call_name}(&__hl_returnSize)"
        else:
            call_expr = f"{call_name}({args_block})" if args_block else f"{call_name}()"

        if ret_kind == "int":
            call_block = f"int __hl_value = {call_expr};"
            emit_block = 'fprintf(__hl_rf, "%d", __hl_value);'
        elif ret_kind == "bool":
            call_block = f"bool __hl_value = {call_expr};"
            emit_block = 'fprintf(__hl_rf, "%s", __hl_value ? "true" : "false");'
        elif ret_kind == "str":
            call_block = f"char* __hl_value = {call_expr};"
            emit_block = (
                'if (__hl_value == NULL) { fputs("null", __hl_rf); '
                '__hl_error = "returned NULL for a string result"; } '
                'else { __hl_print_json_string(__hl_rf, __hl_value); }'
            )
        elif ret_kind == "int_list":
            call_block = f"int* __hl_value = {call_expr};"
            emit_block = (
                'if (__hl_value == NULL && __hl_returnSize > 0) { fputs("null", __hl_rf); '
                '__hl_error = "returned NULL with a non-zero returnSize"; } '
                'else { __hl_print_int_array(__hl_rf, __hl_value, __hl_returnSize); }'
            )
        else:
            call_block = f"char** __hl_value = {call_expr};"
            emit_block = (
                'if (__hl_value == NULL && __hl_returnSize > 0) { fputs("null", __hl_rf); '
                '__hl_error = "returned NULL with a non-zero returnSize"; } '
                'else { __hl_print_str_array(__hl_rf, __hl_value, __hl_returnSize); }'
            )

        block = f"""
        case {index}: {{
            {decl_block}
            {return_size_decl}
            const char* __hl_error = NULL;
            clock_t __hl_t0 = clock();
            {call_block}
            double __hl_ms = 1000.0 * (double)(clock() - __hl_t0) / (double)CLOCKS_PER_SEC;
            FILE* __hl_rf = fopen(__hl_result_path, "w");
            if (!__hl_rf) return 2;
            fprintf(__hl_rf, "{{\\"id\\": {tc_id}, \\"actual\\": ");
            {emit_block}
            fprintf(__hl_rf, ", \\"execution_time_ms\\": %.3f, \\"error\\": ", __hl_ms);
            if (__hl_error == NULL) fputs("null", __hl_rf); else __hl_print_json_string(__hl_rf, __hl_error);
            fputs("}}", __hl_rf);
            fclose(__hl_rf);
            break;
        }}"""
        case_blocks.append(block)

    cases_code = "\n".join(case_blocks)

    c_param_map = {
        "int": ["int"],
        "bool": ["bool"],
        "str": ["char*"],
        "int_list": ["int*", "int"],
        "str_list": ["char**", "int"],
    }
    proto_params: list[str] = []
    for k in param_kinds:
        proto_params.extend(c_param_map[k])
    if ret_kind in {"int_list", "str_list"}:
        proto_params.append("int*")
    proto_sig = ", ".join(proto_params) if proto_params else "void"
    c_ret_map = {
        "int": "int",
        "bool": "bool",
        "str": "char*",
        "int_list": "int*",
        "str_list": "char**",
    }
    forward_decl = f"{c_ret_map[ret_kind]} {call_name}({proto_sig});"

    harness_code = f"""#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdbool.h>
#include <time.h>
#include <ctype.h>
#include <math.h>
#include <limits.h>
#include <stdint.h>

{forward_decl}

static void __hl_print_json_string(FILE* out, const char* value) {{
    const unsigned char* cursor = (const unsigned char*)(value ? value : "");
    fputc('"', out);
    while (*cursor) {{
        unsigned char c = *cursor++;
        switch (c) {{
            case '"': fputs("\\\\\\"", out); break;
            case '\\\\': fputs("\\\\\\\\", out); break;
            case '\\n': fputs("\\\\n", out); break;
            case '\\r': fputs("\\\\r", out); break;
            case '\\t': fputs("\\\\t", out); break;
            case '\\b': fputs("\\\\b", out); break;
            case '\\f': fputs("\\\\f", out); break;
            default:
                if (c < 0x20) fprintf(out, "\\\\u%04x", c);
                else fputc(c, out);
        }}
    }}
    fputc('"', out);
}}

static void __hl_print_int_array(FILE* out, const int* values, int size) {{
    fputc('[', out);
    for (int i = 0; i < size; ++i) {{
        if (i > 0) fputs(", ", out);
        fprintf(out, "%d", values[i]);
    }}
    fputc(']', out);
}}

static void __hl_print_str_array(FILE* out, char** values, int size) {{
    fputc('[', out);
    for (int i = 0; i < size; ++i) {{
        if (i > 0) fputs(", ", out);
        if (values[i] == NULL) fputs("null", out);
        else __hl_print_json_string(out, values[i]);
    }}
    fputc(']', out);
}}

int main(int argc, char** argv) {{
    if (argc < 2) return 2;
    char __hl_result_path[512];
    if (!fgets(__hl_result_path, sizeof(__hl_result_path), stdin)) return 2;
    size_t __hl_rlen = strlen(__hl_result_path);
    while (__hl_rlen > 0 && (__hl_result_path[__hl_rlen - 1] == '\\n' || __hl_result_path[__hl_rlen - 1] == '\\r')) {{
        __hl_result_path[--__hl_rlen] = '\\0';
    }}
    if (__hl_rlen == 0) return 2;
    fclose(stdin);
    int __hl_case_idx = atoi(argv[1]);
    switch (__hl_case_idx) {{
{cases_code}
        default: return 2;
    }}
    return 0;
}}
"""
    temp_dir = tempfile.mkdtemp()
    try:
        solution_path = os.path.join(temp_dir, "solution.c")
        solution_obj = os.path.join(temp_dir, "solution.o")
        harness_path = os.path.join(temp_dir, "harness.c")
        harness_obj = os.path.join(temp_dir, "harness.o")
        exe_path = os.path.join(temp_dir, "harness.exe" if os.name == "nt" else "harness")
        with open(solution_path, "w", encoding="utf-8") as f:
            f.write(user_code or "")
        with open(harness_path, "w", encoding="utf-8") as f:
            f.write(harness_code)

        c_budget = _compile_timeout(timeout)
        sol_comp = subprocess.run(
            [
                compiler,
                "-std=c11",
                "-O2",
                "-include", "stdio.h",
                "-include", "stdlib.h",
                "-include", "string.h",
                "-include", "stdbool.h",
                "-include", "stddef.h",
                "-include", "limits.h",
                "-include", "stdint.h",
                "-include", "math.h",
                "-include", "ctype.h",
                "-c",
                solution_path,
                "-o",
                solution_obj,
            ],
            cwd=temp_dir,
            capture_output=True,
            text=True,
            timeout=c_budget,
        )
        if sol_comp.returncode != 0:
            err_msg = sol_comp.stderr.strip() or "C compilation error"
            return _failed_results(test_cases, err_msg[:300])

        har_comp = subprocess.run(
            [compiler, "-std=c11", "-O2", "-c", harness_path, "-o", harness_obj],
            cwd=temp_dir,
            capture_output=True,
            text=True,
            timeout=c_budget,
        )
        if har_comp.returncode != 0:
            err_msg = har_comp.stderr.strip() or "C harness compilation error"
            return _failed_results(test_cases, err_msg[:300])

        link_proc = subprocess.run(
            [compiler, harness_obj, solution_obj, "-o", exe_path, "-lm"],
            cwd=temp_dir,
            capture_output=True,
            text=True,
            timeout=c_budget,
        )
        if link_proc.returncode != 0:
            err_msg = link_proc.stderr.strip() or "C link error"
            return _failed_results(test_cases, err_msg[:300])

        safe_cases = _test_payload(test_cases)
        return _run_single_case_processes(
            safe_cases,
            lambda idx, _tc, result_path: ([exe_path, str(idx)], f"{result_path}\n"),
            temp_dir,
            timeout,
            "C",
        )
    except subprocess.TimeoutExpired:
        return _failed_results(
            test_cases, f"Time Limit Exceeded (>{int(timeout * 1000)}ms)"
        )
    except Exception as exc:
        return _failed_results(test_cases, str(exc))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _value_type_name(value) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, str):
        return "str"
    if isinstance(value, (list, tuple)):
        if not value:
            return ""
        if all(isinstance(item, bool) for item in value):
            return "bool[]"
        if all(isinstance(item, int) and not isinstance(item, bool) for item in value):
            return "int[]"
        if all(isinstance(item, str) for item in value):
            return "string[]"
    return ""


def _effective_case_params(params: list[dict], test_cases: list[dict]) -> list[dict]:
    """Fills missing parameter types from non-empty sample cases across the suite."""
    inferred_list = [dict(p) if isinstance(p, dict) else {} for p in (params or [])]
    if inferred_list and all(str(p.get("type") or "").strip() for p in inferred_list):
        return inferred_list

    widest = len(inferred_list)
    for tc in test_cases or []:
        raw_inp = tc.get("input") if isinstance(tc, dict) else None
        if isinstance(raw_inp, (list, tuple, dict)):
            widest = max(widest, len(raw_inp))
        elif raw_inp is not None:
            widest = max(widest, 1)

    while len(inferred_list) < widest:
        inferred_list.append({})

    for arg_index in range(widest):
        if str(inferred_list[arg_index].get("type") or "").strip():
            continue
        for tc in test_cases or []:
            raw_inp = tc.get("input") if isinstance(tc, dict) else None
            if isinstance(raw_inp, (list, tuple)):
                if arg_index >= len(raw_inp):
                    continue
                candidate = raw_inp[arg_index]
            elif isinstance(raw_inp, dict):
                vals = list(raw_inp.values())
                if arg_index >= len(vals):
                    continue
                candidate = vals[arg_index]
            elif arg_index == 0:
                candidate = raw_inp
            else:
                continue
            kind = _value_type_name(candidate)
            if kind:
                inferred_list[arg_index]["type"] = kind
                break
    return inferred_list


def _run_java_tests(
    user_code: str,
    test_cases: list[dict],
    signature: dict | None = None,
    timeout: float = TIMEOUT_SECONDS,
) -> list[dict]:
    if not JAVAC_PATH or not JAVA_PATH:
        return _failed_results(
            test_cases,
            "Java compiler (javac/java) is not available on this server.",
        )

    fn_name, params, _, _ = _signature_parts(signature)
    params = _effective_case_params(params, test_cases)
    call_name = fn_name or "solution"

    clean_code = (user_code or "").replace("public class Solution", "class Solution")
    if "class Solution" not in clean_code:
        clean_code = f"class Solution {{\n{clean_code}\n}}"

    case_blocks = []
    for index, tc in enumerate(test_cases):
        tc_id = tc.get("id", index + 1)
        raw_inp = tc.get("input")
        if isinstance(raw_inp, (list, tuple)):
            args_exprs = [
                _py_to_java_expr(value, (params[i].get("type") if i < len(params) else ""))
                for i, value in enumerate(raw_inp)
            ]
        elif isinstance(raw_inp, dict):
            args_exprs = [
                _py_to_java_expr(value, (params[i].get("type") if i < len(params) else ""))
                for i, value in enumerate(raw_inp.values())
            ]
        else:
            args_exprs = [_py_to_java_expr(raw_inp, params[0].get("type") if params else "")]
        args_str = ", ".join(args_exprs)

        block = r"""
        case __CASE_IDX__: {
            long __hl_start = System.nanoTime();
            String __hl_actual = "null";
            String __hl_error = "null";
            try {
                Object __hl_value = sol.__CALL_NAME__(__ARGS__);
                __hl_actual = toJson(__hl_value);
            } catch (Throwable __hl_thrown) {
                Throwable __hl_cause = __hl_thrown.getCause() != null ? __hl_thrown.getCause() : __hl_thrown;
                __hl_error = quote("Error: " + __hl_cause);
            }
            long __hl_ms = (System.nanoTime() - __hl_start) / 1000000L;
            String __hl_json = "{\"id\": __TC_ID__, \"actual\": " + __hl_actual + ", \"execution_time_ms\": " + __hl_ms + ", \"error\": " + __hl_error + "}";
            try (java.io.Writer __hl_w = new java.io.OutputStreamWriter(new java.io.FileOutputStream(__hl_resultPath), java.nio.charset.StandardCharsets.UTF_8)) {
                __hl_w.write(__hl_json);
            }
            break;
        }"""
        block = (
            block.replace("__CASE_IDX__", str(index))
            .replace("__CALL_NAME__", call_name)
            .replace("__ARGS__", args_str)
            .replace("__TC_ID__", str(tc_id))
        )
        case_blocks.append(block)

    cases_code = "\n".join(case_blocks)

    harness_code = r"""import java.util.*;

public class __HLHarness {
    static String quote(String value) {
        if (value == null) return "null";
        StringBuilder sb = new StringBuilder("\"");
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            if (c == '"') sb.append("\\\"");
            else if (c == '\\') sb.append("\\\\");
            else if (c == '\n') sb.append("\\n");
            else if (c == '\r') sb.append("\\r");
            else if (c == '\t') sb.append("\\t");
            else if (c == '\b') sb.append("\\b");
            else if (c == '\f') sb.append("\\f");
            else if (c < 0x20) sb.append(String.format("\\u%04x", (int) c));
            else sb.append(c);
        }
        sb.append("\"");
        return sb.toString();
    }

    static String toJson(Object obj) {
        if (obj == null) return "null";
        if (obj instanceof String) return quote((String) obj);
        if (obj instanceof Character) return quote(String.valueOf(obj));
        if (obj instanceof Boolean || obj instanceof Number) return String.valueOf(obj);
        if (obj instanceof int[]) return Arrays.toString((int[]) obj);
        if (obj instanceof long[]) return Arrays.toString((long[]) obj);
        if (obj instanceof double[]) return Arrays.toString((double[]) obj);
        if (obj instanceof boolean[]) return Arrays.toString((boolean[]) obj);
        if (obj instanceof Object[]) {
            StringBuilder sb = new StringBuilder("[");
            Object[] arr = (Object[]) obj;
            for (int i = 0; i < arr.length; i++) {
                if (i > 0) sb.append(", ");
                sb.append(toJson(arr[i]));
            }
            sb.append("]");
            return sb.toString();
        }
        if (obj instanceof Collection<?>) {
            StringBuilder sb = new StringBuilder("[");
            int i = 0;
            for (Object item : (Collection<?>) obj) {
                if (i++ > 0) sb.append(", ");
                sb.append(toJson(item));
            }
            sb.append("]");
            return sb.toString();
        }
        return quote(String.valueOf(obj));
    }

    public static void main(String[] args) throws Exception {
        if (args.length < 1) System.exit(2);
        java.io.BufferedReader __hl_br = new java.io.BufferedReader(
            new java.io.InputStreamReader(System.in, java.nio.charset.StandardCharsets.UTF_8)
        );
        String __hl_resultPath = __hl_br.readLine();
        System.setIn(new java.io.ByteArrayInputStream(new byte[0]));
        if (__hl_resultPath == null || __hl_resultPath.trim().isEmpty()) System.exit(2);
        __hl_resultPath = __hl_resultPath.trim();
        int __hl_caseIdx = Integer.parseInt(args[0]);
        Solution sol = new Solution();
        switch (__hl_caseIdx) {
__CASES__
            default: System.exit(2);
        }
    }
}
"""
    harness_code = harness_code.replace("__CASES__", cases_code)

    temp_dir = tempfile.mkdtemp()
    try:
        solution_path = os.path.join(temp_dir, "Solution.java")
        harness_path = os.path.join(temp_dir, "__HLHarness.java")
        with open(solution_path, "w", encoding="utf-8") as f:
            f.write(clean_code)
        with open(harness_path, "w", encoding="utf-8") as f:
            f.write(harness_code)

        comp_proc = subprocess.run(
            [JAVAC_PATH, "-encoding", "UTF-8", solution_path, harness_path],
            cwd=temp_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_compile_timeout(timeout),
        )
        if comp_proc.returncode != 0:
            err_msg = comp_proc.stderr.strip() or "Java compilation error"
            return _failed_results(test_cases, err_msg[:300])

        safe_cases = _test_payload(test_cases)
        java_base_cmd = [
            JAVA_PATH,
            "-Dfile.encoding=UTF-8",
            "-Dstdout.encoding=UTF-8",
            "-Dstderr.encoding=UTF-8",
            "-Dsun.stdout.encoding=UTF-8",
            "-Dsun.stderr.encoding=UTF-8",
            "-cp",
            temp_dir,
            "__HLHarness",
        ]
        return _run_single_case_processes(
            safe_cases,
            lambda idx, _tc, result_path: (java_base_cmd + [str(idx)], f"{result_path}\n"),
            temp_dir,
            timeout,
            "Java",
        )
    except subprocess.TimeoutExpired:
        return _failed_results(
            test_cases, f"Time Limit Exceeded (>{int(timeout * 1000)}ms)"
        )
    except Exception as exc:
        return _failed_results(test_cases, str(exc))
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


_REFERENCE_HARNESS = '''import inspect
import json

# --- reference solution (model-generated, untrusted) ---
__CODE__

payload = json.loads(__PAYLOAD__)
inputs = payload.get("inputs") or []
declared = int(payload.get("declared_param_count") or 1)
declared_name = payload.get("function_name") or ""

import builtins as _builtins_mod

fn = None
if declared_name:
    fn = globals().get(declared_name)
    if not callable(fn):
        sol_cls = globals().get("Solution")
        fn = None
        if isinstance(sol_cls, type):
            try:
                fn = getattr(sol_cls(), declared_name, None)
            except Exception:
                fn = None
else:
    fn = globals().get("solution")
    if fn is None:
        sol_cls = globals().get("Solution")
        if isinstance(sol_cls, type):
            try:
                inst = sol_cls()
                for meth in ("solution", "solve", "run"):
                    if callable(getattr(inst, meth, None)):
                        fn = getattr(inst, meth)
                        break
                if fn is None:
                    methods = [
                        getattr(inst, m)
                        for m in dir(inst)
                        if callable(getattr(inst, m)) and not m.startswith("_")
                    ]
                    fn = methods[0] if methods else None
            except Exception:
                fn = None
    if fn is None:
        excluded = {
            "inspect", "json", "payload", "inputs", "declared", "declared_name",
            "fn", "sol_cls", "inst", "meth", "methods", "results", "index",
            "raw", "entry", "value", "norm", "num_params", "excluded",
            "candidates", "cand",
        }
        candidates = [
            v
            for k, v in list(globals().items())
            if callable(v) and not k.startswith("_") and k not in excluded
        ]
        if candidates:
            cand = candidates[-1]
            if isinstance(cand, type):
                try:
                    inst = cand()
                    methods = [
                        getattr(inst, m)
                        for m in dir(inst)
                        if callable(getattr(inst, m)) and not m.startswith("_")
                    ]
                    fn = methods[0] if methods else cand
                except Exception:
                    fn = cand
            else:
                fn = cand

num_params = declared
if callable(fn):
    try:
        num_params = len(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        num_params = declared

results = []
for index, raw in enumerate(inputs):
    entry = {
        "index": index,
        "ok": False,
        "value": None,
        "normalized_input": raw,
        "error": None,
    }
    try:
        if not callable(fn):
            raise NameError("no callable solution function was defined")
        # Same argument convention the grading harness uses: a list whose
        # length matches the parameter count is unpacked, otherwise a
        # single-parameter callable receives it as one argument.
        if isinstance(raw, list):
            if len(raw) == num_params:
                value = fn(*raw)
                norm = raw
            elif num_params == 1:
                value = fn(raw)
                norm = [raw]
            else:
                value = fn(*raw)
                norm = raw
        else:
            value = fn(raw)
            norm = [raw]
        # Expected values are stored as JSON, so a solution returning an
        # unserialisable object is a defect worth reporting here.
        json.dumps(value)
        entry["ok"] = True
        entry["value"] = value
        entry["normalized_input"] = norm
    except BaseException as exc:
        entry["error"] = "%s: %s" % (type(exc).__name__, exc)
    results.append(entry)

_builtins_mod.print(
    json.dumps(
        {
            "has_callable": callable(fn),
            "num_params": num_params,
            "results": results,
        }
    )
)
'''


def run_reference_solution_local(
    code: str,
    inputs: list,
    declared_param_count: int = 1,
    function_name: str = "",
    timeout: float | None = None,
) -> dict:
    """Runs an untrusted reference solution in the sandbox and returns its outputs.

    Used to compute the expected values of a generated coding problem. Every
    callable invocation happens in the child process, so a reference solution
    that never returns is killed by the timeout instead of pinning an API
    worker, and the generated code never runs inside the API process.

    Returns ``{"ok", "has_callable", "num_params", "results", "error"}`` where
    each result carries ``ok``, ``value``, ``normalized_input`` and ``error``.
    """
    _require_sandbox_container()
    per_case_budget = max(
        1.0,
        float(timeout if timeout is not None else TIMEOUT_SECONDS),
    )
    # One process executes every input, so the wall-clock cap has to cover the
    # whole batch; it stays bounded and the process tree is killed on expiry.
    budget = per_case_budget * 3
    clean_code = (code or "").replace("\t", "    ")
    payload = json.dumps(
        {
            "inputs": list(inputs),
            "declared_param_count": int(declared_param_count or 1),
            "function_name": str(function_name or ""),
        }
    )
    # Substitute the payload first so solution text cannot collide with the
    # placeholder that is replaced afterwards.
    harness = _REFERENCE_HARNESS.replace("__PAYLOAD__", repr(payload)).replace(
        "__CODE__", clean_code
    )

    temp_path = None
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".py", encoding="utf-8", delete=False) as tf:
            tf.write(harness)
            temp_path = tf.name

        returncode, stdout, stderr = _run_process(
            [PYTHON_PATH, temp_path],
            cwd=os.path.dirname(temp_path),
            timeout=budget,
        )
        if returncode != 0:
            detail = (stderr or "").strip().splitlines()
            return {
                "ok": False,
                "has_callable": False,
                "num_params": 0,
                "results": [],
                "error": detail[-1][:300] if detail else "Python runtime execution error",
            }
        stdout_lines = stdout.strip().splitlines()
        if not stdout_lines:
            return {
                "ok": False,
                "has_callable": False,
                "num_params": 0,
                "results": [],
                "error": "Reference solution produced no output (the process exited early)",
            }
        parsed = json.loads(stdout_lines[-1])
        parsed["ok"] = True
        parsed.setdefault("error", "")
        return parsed
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "has_callable": False,
            "num_params": 0,
            "results": [],
            "error": f"Reference solution timed out (>{int(budget * 1000)}ms)",
        }
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except Exception:
                pass


def execute_code_submission_local(
    language: str,
    code: str,
    test_cases: list[dict],
    signature: dict | None = None,
    timeout: float | None = None,
) -> dict:
    """Executes code inside the sandbox container and returns per-case results.

    ``signature`` is the problem's declared function name and parameter types.
    When supplied, every harness calls exactly that function; it never falls
    back to an arbitrary top-level callable. Harnesses report the actual return
    value as JSON and the canonical comparison happens in Python.

    This function is the *inside-the-container* executor. The API process must
    call ``backend.services.code_runner`` instead, which routes through Docker.
    """
    _require_sandbox_container()
    lang = (language or "javascript").lower().strip()
    timeout = max(0.5, float(timeout if timeout is not None else TIMEOUT_SECONDS))
    _, _, _, order_matters = _signature_parts(signature)

    if lang in {"javascript", "js", "node"}:
        results = _run_node_tests(code, test_cases, signature=signature, timeout=timeout)
    elif lang in {"python", "py", "python3"}:
        results = _run_python_tests(code, test_cases, signature=signature, timeout=timeout)
    elif lang in {"java"}:
        results = _run_java_tests(code, test_cases, signature=signature, timeout=timeout)
    elif lang in {"cpp", "c++"}:
        results = _run_cpp_tests(code, test_cases, signature=signature, timeout=timeout)
    elif lang in {"c"}:
        results = _run_c_tests(code, test_cases, signature=signature, timeout=timeout)
    else:
        results = _failed_results(
            test_cases,
            f"{lang or 'unknown'} execution is not available.",
        )

    has_expected = any(
        isinstance(tc, dict) and ("expected" in tc or "expected_output" in tc)
        for tc in test_cases
    )
    if has_expected:
        results = _finalize_results(results, test_cases, order_matters)
        passed_count = sum(1 for r in results if r.get("passed"))
        total_count = len(test_cases)
        return {
            "language": lang,
            "passed_count": passed_count,
            "tests_passed": passed_count,
            "total_count": total_count,
            "total_tests": total_count,
            "all_passed": passed_count == total_count and total_count > 0,
            "results": results,
        }

    return {
        "language": lang,
        "results": results,
    }

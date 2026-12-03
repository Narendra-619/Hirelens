"""Sandbox container entrypoint.

Reads one JSON request from stdin, executes it with the local executor, and
prints exactly one JSON result to stdout. This file runs only inside the
locked-down runner container.
"""

from __future__ import annotations

import json
import sys

from backend.services.code_executor import (
    execute_code_submission_local,
    run_reference_solution_local,
)


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception as exc:  # noqa: BLE001 - returned as a structured error
        print(json.dumps({"ok": False, "error": f"Invalid sandbox payload: {exc}"}))
        return 2

    try:
        if payload.get("mode") == "reference":
            result = run_reference_solution_local(
                payload.get("code") or "",
                payload.get("inputs") or [],
                declared_param_count=int(payload.get("declared_param_count") or 1),
                function_name=str(payload.get("function_name") or ""),
                timeout=payload.get("timeout"),
            )
        elif payload.get("mode") == "submission":
            result = execute_code_submission_local(
                str(payload.get("language") or "python"),
                payload.get("code") or "",
                payload.get("test_cases") or [],
                signature=payload.get("signature"),
                timeout=payload.get("timeout"),
            )
        else:
            result = {"ok": False, "error": "Unknown sandbox mode."}
    except Exception as exc:  # noqa: BLE001 - never leak a traceback as the result
        result = {"ok": False, "error": f"Sandbox executor error: {exc}"}

    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

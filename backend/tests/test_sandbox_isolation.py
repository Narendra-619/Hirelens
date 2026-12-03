"""Docker sandbox isolation tests.

These tests execute hostile candidate code. They must never run on the host:
the ``require_sandbox`` fixture fails before any code is submitted when the
sandbox is not configured.
"""

from __future__ import annotations

import pytest

import backend.services.code_runner as code_runner


def _run_python(code: str, expected):
    return code_runner.execute_code_submission(
        "python",
        code,
        [{"id": 1, "input": [], "expected": expected}],
        signature={
            "function_name": "solution",
            "parameters": [],
            "return_type": "int" if not isinstance(expected, list) else "list",
        },
    )


def test_cannot_read_host_env_or_repo_files(require_sandbox):
    code = r"""
def solution():
    import os
    paths = [
        "/mnt/d/Projects of yesterday/resume screener/resume screener/.env",
        "/mnt/d/Projects of yesterday/resume screener/resume screener/README.md",
        "/workspace/.env",
        "/workspace/README.md",
        "/opt/runner/.env",
    ]
    return sum(1 for path in paths if os.path.exists(path))
"""
    result = _run_python(code, 0)
    assert result["all_passed"] is True, result


def test_cannot_open_network_sockets(require_sandbox):
    code = r"""
def solution():
    import socket
    try:
        socket.create_connection(("1.1.1.1", 80), timeout=1)
        return 1
    except OSError:
        return 0
"""
    result = _run_python(code, 0)
    assert result["all_passed"] is True, result


def test_root_filesystem_is_read_only_and_tmp_is_writable(require_sandbox):
    code = r"""
def solution():
    root = 0
    tmp = 0
    try:
        with open("/hostwrite", "w", encoding="utf-8") as handle:
            handle.write("x")
        root = 1
    except OSError:
        root = 0
    try:
        with open("/tmp/sandbox-ok", "w", encoding="utf-8") as handle:
            handle.write("x")
        tmp = 1
    except OSError:
        tmp = 0
    return [root, tmp]
"""
    result = _run_python(code, [0, 1])
    assert result["all_passed"] is True, result


def test_memory_limit_kills_allocation(require_sandbox):
    code = r"""
def solution():
    block = bytearray(2 * 1024 * 1024 * 1024)
    return len(block)
"""
    result = _run_python(code, 1)
    assert result["all_passed"] is False, result
    assert any(item.get("error") for item in result["results"]), result


def test_timeout_kills_infinite_loop(require_sandbox):
    code = r"""
def solution():
    while True:
        pass
"""
    result = _run_python(code, 1)
    assert result["all_passed"] is False, result
    assert any(
        marker in str(item.get("error") or "").lower()
        for item in result["results"]
        for marker in ("timed out", "time limit exceeded")
    ), result

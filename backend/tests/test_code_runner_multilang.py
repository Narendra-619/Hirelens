"""Unit tests for multi-language execution in code_runner.py (Python, JS, Java, C++, C)."""

import pytest
from backend.services.code_runner import (
    execute_code_submission,
    SUPPORTED_LANGUAGES,
    GCC_PATH,
    JAVAC_PATH,
    JAVA_PATH,
    GPP_PATH,
)


def test_supported_languages_includes_all():
    assert "javascript" in SUPPORTED_LANGUAGES
    assert "python" in SUPPORTED_LANGUAGES
    assert "java" in SUPPORTED_LANGUAGES
    assert "cpp" in SUPPORTED_LANGUAGES
    assert "c" in SUPPORTED_LANGUAGES


def test_python_execution():
    code = """def solution(nums, target):
    seen = {}
    for i, x in enumerate(nums):
        if target - x in seen:
            return [seen[target - x], i]
        seen[x] = i
    return []
"""
    test_cases = [
        {"id": 1, "input": [[2, 7, 11, 15], 9], "expected": [0, 1]},
        {"id": 2, "input": [[3, 2, 4], 6], "expected": [1, 2]},
    ]
    res = execute_code_submission("python", code, test_cases)
    assert res["all_passed"] is True
    assert res["passed_count"] == 2


def test_javascript_execution():
    code = """function solution(nums, target) {
    const map = new Map();
    for (let i = 0; i < nums.length; i++) {
        const comp = target - nums[i];
        if (map.has(comp)) return [map.get(comp), i];
        map.set(nums[i], i);
    }
    return [];
}
"""
    test_cases = [
        {"id": 1, "input": [[2, 7, 11, 15], 9], "expected": [0, 1]},
        {"id": 2, "input": [[3, 2, 4], 6], "expected": [1, 2]},
    ]
    res = execute_code_submission("javascript", code, test_cases)
    assert res["all_passed"] is True
    assert res["passed_count"] == 2


@pytest.mark.skipif(not (JAVAC_PATH and JAVA_PATH), reason="Java SDK not installed on host")
def test_java_execution():
    code = """import java.util.*;

class Solution {
    public int[] solution(int[] nums, int target) {
        Map<Integer, Integer> map = new HashMap<>();
        for (int i = 0; i < nums.length; i++) {
            int comp = target - nums[i];
            if (map.containsKey(comp)) return new int[]{map.get(comp), i};
            map.put(nums[i], i);
        }
        return new int[0];
    }
}
"""
    test_cases = [
        {"id": 1, "input": [[2, 7, 11, 15], 9], "expected": [0, 1]},
        {"id": 2, "input": [[3, 2, 4], 6], "expected": [1, 2]},
    ]
    res = execute_code_submission("java", code, test_cases)
    assert res["all_passed"] is True
    assert res["passed_count"] == 2


@pytest.mark.skipif(not GPP_PATH, reason="g++ compiler not installed on host")
def test_cpp_execution():
    code = """#include <vector>
#include <unordered_map>
using namespace std;

class Solution {
public:
    vector<int> solution(vector<int>& nums, int target) {
        unordered_map<int, int> map;
        for (int i = 0; i < (int)nums.size(); i++) {
            int comp = target - nums[i];
            if (map.count(comp)) return {map[comp], i};
            map[nums[i]] = i;
        }
        return {};
    }
};
"""
    test_cases = [
        {"id": 1, "input": [[2, 7, 11, 15], 9], "expected": [0, 1]},
        {"id": 2, "input": [[3, 2, 4], 6], "expected": [1, 2]},
    ]
    res = execute_code_submission("cpp", code, test_cases)
    assert res["all_passed"] is True
    assert res["passed_count"] == 2


@pytest.mark.skipif(not GCC_PATH, reason="gcc compiler not installed on host")
def test_c_execution():
    code = r"""
#include <stdio.h>
#include <stdlib.h>

int* solution(int* nums, int numsSize, int target, int* returnSize) {
    for (int i = 0; i < numsSize; i++) {
        for (int j = i + 1; j < numsSize; j++) {
            if (nums[i] + nums[j] == target) {
                int* out = malloc(sizeof(int) * 2);
                out[0] = i;
                out[1] = j;
                *returnSize = 2;
                return out;
            }
        }
    }
    *returnSize = 0;
    return NULL;
}
"""
    test_cases = [
        {"id": 1, "input": [[2, 7, 11, 15], 9], "expected": [0, 1]},
        {"id": 2, "input": [[3, 2, 4], 6], "expected": [1, 2]},
    ]
    res = execute_code_submission("c", code, test_cases)
    assert res["all_passed"] is True
    assert res["passed_count"] == 2


def _typed_codes_for_filter_logs() -> dict[str, str]:
    return {
        "python": (
            "def filterLogs(logs, needle):\n"
            "    return [entry for entry in logs if needle in entry]\n"
        ),
        "javascript": (
            "function filterLogs(logs, needle) {\n"
            "    return logs.filter((entry) => entry.includes(needle));\n"
            "}\n"
        ),
        "java": (
            "class Solution {\n"
            "    public String[] filterLogs(String[] logs, String needle) {\n"
            "        java.util.List<String> out = new java.util.ArrayList<>();\n"
            "        for (String entry : logs) if (entry.contains(needle)) out.add(entry);\n"
            "        return out.toArray(new String[0]);\n"
            "    }\n"
            "}\n"
        ),
        "cpp": (
            "class Solution {\n"
            "public:\n"
            "    vector<string> filterLogs(vector<string>& logs, string needle) {\n"
            "        vector<string> out;\n"
            "        for (auto& entry : logs) if (entry.find(needle) != string::npos) out.push_back(entry);\n"
            "        return out;\n"
            "    }\n"
            "};\n"
        ),
        "c": r"""
#include <stdlib.h>
#include <string.h>

char** filterLogs(char** logs, int logsSize, char* needle, int* returnSize) {
    char** out = malloc(sizeof(char*) * (logsSize ? logsSize : 1));
    int count = 0;
    for (int i = 0; i < logsSize; i++) {
        if (strstr(logs[i], needle)) out[count++] = logs[i];
    }
    *returnSize = count;
    return out;
}
""",
    }


def _available_typed_codes() -> dict[str, str]:
    available = {"python", "javascript"}
    if JAVAC_PATH and JAVA_PATH:
        available.add("java")
    if GPP_PATH:
        available.add("cpp")
    if GCC_PATH:
        available.add("c")
    return {
        language: code
        for language, code in _typed_codes_for_filter_logs().items()
        if language in available
    }


def test_typed_list_str_return_across_languages():
    signature = {
        "function_name": "filterLogs",
        "parameters": [
            {"name": "logs", "type": "list[str]"},
            {"name": "needle", "type": "str"},
        ],
        "return_type": "list[str]",
    }
    test_cases = [
        {
            "id": 1,
            "input": [["ok 200", 'bad "quoted" 500', "path\\to 502"], "bad"],
            "expected": ['bad "quoted" 500'],
        },
        {"id": 2, "input": [["a", "b"], "z"], "expected": []},
    ]

    for language, code in _available_typed_codes().items():
        result = execute_code_submission(
            language, code, test_cases, signature=signature
        )
        assert result["all_passed"] is True, (language, result["results"])


def _typed_codes_for_echo() -> dict[str, str]:
    return {
        "python": "def echoText(text):\n    return text\n",
        "javascript": "function echoText(text) { return text; }\n",
        "java": (
            "class Solution {\n"
            "    public String echoText(String text) { return text; }\n"
            "}\n"
        ),
        "cpp": (
            "class Solution {\n"
            "public:\n"
            "    string echoText(string text) { return text; }\n"
            "};\n"
        ),
        "c": "char* echoText(char* text) { return text; }\n",
    }


def test_typed_str_return_escapes_json_across_languages():
    signature = {
        "function_name": "echoText",
        "parameters": [{"name": "text", "type": "str"}],
        "return_type": "str",
    }
    values = [
        'héllo "world"\nline2',
        "path\\to\\file\tend",
    ]
    test_cases = [
        {"id": index + 1, "input": [value], "expected": value}
        for index, value in enumerate(values)
    ]

    for language, code in _typed_codes_for_echo().items():
        if language not in _available_typed_codes():
            continue
        result = execute_code_submission(
            language, code, test_cases, signature=signature
        )
        assert result["all_passed"] is True, (language, result["results"])


